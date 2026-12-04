"""
boot_programmer.py - lädt ein Firmware-Image (Intel HEX) über die serielle Schnittstelle
in den Gen2-Bootloader (FirmwareBootloaderGen2) und schreibt es in den Flash.

Usage:

    boot_programmer <hex_file> [--port <port>] [--command-buffer-size <n>]
                    [--connect-baud-rates <baud> ...] [--init-baud-rate <baud>] [--no-baud-rate-switch]

    hex_file                - Intel HEX file of the boot image
    --port                  - serial port, e.g. COM6; SIM = simulated target (default)
    --command-buffer-size   - target command buffer size (default: query the target)
    --connect-baud-rates    - baud rates tried in this order (default: 115200 1500000)
    --init-baud-rate        - baud rate used after connecting (default: 1500000)
    --no-baud-rate-switch   - keep the baud rate used to connect
    -v, --verbose           - dump every frame (TX / RX), target text / log output and each chunk;
                              without -v a progress bar is shown for the transfer and the verify

Ablauf wie im BootImagerGen2: Verbinden (GetId), Baudrate umschalten, Command-Buffer-Größe
abfragen, ResetBootImageSource, AddToBootImageSource in Blöcken, WriteBootImageToFlash.
Die seriellen Kommandos des Targets stehen in bootloader_commands.py.
"""
import argparse
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from k6u.tools.bootloader_commands import (
    BAUD_RATE_FAST,
    BAUD_RATE_SLOW,
    BOOTLOADER_ID,
    DEFAULT_TIMEOUT,
    BootloaderError,
    BootloaderSerialDevice,
    CommandId,
    ProtocolSerialDevice,
    PySerialDevice,
    SerialDevice,
    decode_frame,
    encode_frame,
    encode_string,
    maximum_chunk_size,
)


class Progress:
    """Progress bar on one console line ("\r"), or one line per step with verbose.

    Other output during the bar must go through message(), so it starts on a new line."""

    WIDTH = 40

    def __init__(self, label: str, total: int, verbose: bool = False) -> None:
        self.label = label
        self.total = total
        self.verbose = verbose
        self.start = time.monotonic()
        self.active = False  # bar line is open (no newline yet)

    def update(self, done: int, step_text: str = "") -> None:
        if self.verbose:
            if step_text:
                print(step_text)
            return
        pct = 100 * done // self.total if self.total else 100
        filled = self.WIDTH * done // self.total if self.total else self.WIDTH
        secs = time.monotonic() - self.start
        rate = f"{done / secs / 1024:.1f} KiB/s" if secs > 0 and done else ""
        print(f"\r{self.label} [{'#' * filled}{'.' * (self.WIDTH - filled)}] {pct:3d}% "
              f"{done}/{self.total} bytes {rate}  ", end="", flush=True)
        self.active = True

    def message(self, text: str) -> None:
        if self.active:
            print()
            self.active = False
        print(text)

    def finish(self) -> None:
        if not self.verbose:
            self.update(self.total)
            print()
            self.active = False


def _message(progress: "Progress | None", text: str) -> None:
    if progress is not None:
        progress.message(text)
    else:
        print(text)


@dataclass(frozen=True)
class BootImageRecord:
    record_type: int
    offset: int
    content: bytes = b""


def parse_intel_hex(path: Path) -> list[BootImageRecord]:
    records = []
    has_eof = False
    for line_number, raw_line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if has_eof:
            raise ValueError(f"line {line_number}: data found after end-of-file record")
        if not line.startswith(":"):
            raise ValueError(f"line {line_number}: expected ':' at start of Intel HEX record")
        try:
            raw = bytes.fromhex(line[1:])
        except ValueError as error:
            raise ValueError(f"line {line_number}: invalid hexadecimal record") from error
        if len(raw) < 5:
            raise ValueError(f"line {line_number}: record is too short")

        length = raw[0]
        address = int.from_bytes(raw[1:3], "big")
        record_type = raw[3]
        content = raw[4:-1]
        if len(content) != length or sum(raw) & 0xFF:
            raise ValueError(f"line {line_number}: byte count or checksum is invalid")

        if record_type == 0x00:
            records.append(BootImageRecord(0, address, content))
        elif record_type == 0x01:
            if length != 0 or address != 0:
                raise ValueError(f"line {line_number}: malformed end-of-file record")
            records.append(BootImageRecord(1, 0))
            has_eof = True
        elif record_type == 0x04:
            if length != 2 or address != 0:
                raise ValueError(f"line {line_number}: malformed extended linear address record")
            records.append(BootImageRecord(4, 0, content))
        else:
            raise ValueError(f"line {line_number}: unsupported Intel HEX record type 0x{record_type:02X}")

    if not has_eof:
        raise ValueError("Intel HEX file has no end-of-file record")
    return records


def make_binary_boot_image(records: list[BootImageRecord]) -> bytes:
    encoded_records = bytearray()
    for record in records:
        if len(record.content) > 0xFF:
            raise ValueError("boot-image data record exceeds 255 bytes")
        if record.offset < 0 or record.offset > 0xFFFF:
            raise ValueError("boot-image record offset is out of range")
        body = bytes((len(record.content),))
        body += struct.pack(">H", record.offset)
        body += bytes((record.record_type,)) + record.content
        encoded_records.extend(body)
        encoded_records.append((-sum(body)) & 0xFF)

    header = struct.pack(">4sBBI", b"iRec", 2, 0, len(encoded_records))
    return header + encoded_records


# The bootloader takes one byte per main loop pass out of its 8 KB FTDI receive buffer; a full size
# frame (8179 bytes at 1.5 Mbit/s) overflows it when the loop stalls (e.g. debug output), so the
# default chunk is smaller than the command buffer allows.
DEFAULT_MAX_CHUNK_SIZE = 512
DEFAULT_RETRIES = 3
VERIFY_BLOCK_SIZE = 16384  # ~22 kB Base64 answer: 0.15 s at 1.5 Mbit/s, 2 s at 115200
VERIFY_TIMEOUT = 10.0


class SimulatedTarget:
    """Minimal stand-in for FirmwareBootloaderGen2 with the same request/response layouts."""

    COMMAND_BUFFER_SIZE = 8192  # CFG_ASC_FTDI_RX_BUFFER_SIZE

    def __init__(self, baud_rate: int) -> None:
        self.baud_rate = baud_rate
        self.pending_baud_rate = None
        self.boot_image_source = bytearray()
        self.flashed_image = b""

    def handle_frame(self, frame: bytes, baud_rate: int) -> bytes:
        if baud_rate != self.baud_rate:
            raise TimeoutError(f"no response at {baud_rate} bps")
        command_id, command_data = decode_frame(frame)

        if command_id == CommandId.GET_ID:
            response_data = encode_string(f"{BOOTLOADER_ID} (simulated)")
        elif command_id == CommandId.GET_COMMAND_BUFFER_SIZE:
            response_data = struct.pack("<I", self.COMMAND_BUFFER_SIZE)
        elif command_id == CommandId.SET_BAUD_RATE:
            if len(command_data) != 4:
                raise ValueError("baud-rate command must contain a 32-bit rate")
            self.pending_baud_rate = struct.unpack("<I", command_data)[0]
            response_data = b""
        elif command_id == CommandId.RESET_BOOT_IMAGE_SOURCE:
            self.boot_image_source.clear()
            response_data = b""
        elif command_id == CommandId.ADD_TO_BOOT_IMAGE_SOURCE:
            if len(command_data) < 8:
                raise ValueError("add-to-source command is truncated")
            offset, count = struct.unpack("<II", command_data[:8])
            chunk = command_data[8:]
            if count != len(chunk) or offset != len(self.boot_image_source):
                raise ValueError("target rejected chunk count or offset")
            self.boot_image_source.extend(chunk)
            response_data = struct.pack("<I", offset + count)  # firmware: offset passed by reference
        elif command_id == CommandId.READ_BOOT_IMAGE_SOURCE:
            offset, count = struct.unpack("<II", command_data)
            response_data = command_data + bytes(self.boot_image_source[offset:offset + count])
        elif command_id == CommandId.GET_BOOT_IMAGE_SOURCE_SIZE:
            response_data = struct.pack("<I", len(self.boot_image_source))
        elif command_id == CommandId.WRITE_BOOT_IMAGE_TO_FLASH:
            if command_data:
                raise ValueError("write-to-flash command has unexpected data")
            self.flashed_image = bytes(self.boot_image_source)
            response_data = b""
        else:
            raise ValueError(f"target received unknown command 0x{command_id:04X}")

        return encode_frame(command_id, response_data)


class SimulatedSerialDevice:
    def __init__(self, target: SimulatedTarget) -> None:
        self.target = target
        self.baud_rate = None
        self.pending_response = b""

    def open_port(self, port_name: str, baud_rate: int) -> None:
        self.baud_rate = baud_rate
        print(f"Opening simulated port {port_name} at {baud_rate} bps")

    def close_port(self) -> None:
        self.baud_rate = None
        print("Closing simulated port")

    def write_bytes(self, frame: bytes) -> None:
        if self.baud_rate is None:
            raise RuntimeError("serial port is not open")
        self.pending_response = self.target.handle_frame(frame, self.baud_rate)

    def read_frame(self, timeout: float = DEFAULT_TIMEOUT) -> bytes:
        response = self.pending_response
        self.pending_response = b""
        if not response:
            raise TimeoutError("simulated target did not respond")
        if self.target.pending_baud_rate is not None:
            self.target.baud_rate = self.target.pending_baud_rate
            self.target.pending_baud_rate = None
        return response


def connect_device(
    serial: SerialDevice,
    device: BootloaderSerialDevice,
    port_name: str,
    connect_baud_rates: list[int],
    init_baud_rate: int | None,
    ignore_id: bool = False,
) -> None:
    print("Probing target baud rates...")
    connected_baud_rate = None
    for baud_rate in connect_baud_rates:
        serial.open_port(port_name, baud_rate)
        try:
            target_id = device.initialize()
            connected_baud_rate = baud_rate
            break
        except TimeoutError as error:
            print(f"No response at {baud_rate} bps: {error}")
            serial.close_port()

    if connected_baud_rate is None:
        raise TimeoutError("no matching baud rate and/or target response")
    print(f"Connected at {connected_baud_rate} bps, target id '{target_id}'")
    if not target_id.startswith(BOOTLOADER_ID) and not ignore_id:
        raise ValueError(
            f"target id is '{target_id}', not '{BOOTLOADER_ID}': the box runs the application, not the "
            "bootloader. Start the bootloader first (boot switch / jumper RST1, then reset) "
            "or use --ignore-id."
        )

    if init_baud_rate is not None and init_baud_rate != connected_baud_rate:
        print(f"Switching target baud rate to {init_baud_rate} bps...")
        device.set_baud_rate(init_baud_rate)
        serial.close_port()
        serial.open_port(port_name, init_baud_rate)
        device.initialize()
        print(f"Reconnected at {init_baud_rate} bps")


def add_chunk_with_retry(
    device: BootloaderSerialDevice, offset: int, chunk: bytes, retries: int, progress: Progress | None = None
) -> None:
    """Send one chunk; on an error re-sync with GetBootImageSourceSize and send it again.

    The bootloader only appends when offset == current source size, so the size tells whether
    the failed attempt was stored (lost response) or not (lost / corrupted request bytes).
    """
    for attempt in range(retries + 1):
        try:
            device.add_to_boot_image_source(offset, chunk)
            return
        except (BootloaderError, TimeoutError, ValueError) as error:
            if attempt == retries:
                raise
            _message(progress, f"  chunk at offset {offset} failed ({error}), retry {attempt + 1}/{retries}")
        size = device.get_boot_image_source_size()
        if size == offset + len(chunk):
            _message(progress, "  target has the chunk already (response was lost)")
            return
        if size != offset:
            raise ValueError(f"target boot-image source size is {size}, expected {offset} or {offset + len(chunk)}")


def verify_boot_image_source(
    device: BootloaderSerialDevice, image: bytes, block_size: int = VERIFY_BLOCK_SIZE, verbose: bool = False
) -> None:
    """Read the staged image back and compare it with the sent one.

    AddToBootImageSource has no checksum: a corrupted (not dropped) character can still be valid
    Base64, then wrong bytes are stored and the bootloader fails later with "loading boot image failed".
    A mismatching block is read twice, so an error on the way back is not reported as bad data.
    """
    size = device.get_boot_image_source_size()
    if size != len(image):
        raise ValueError(f"target boot-image source size is {size}, expected {len(image)}")
    bad = []
    if not verbose:
        print("Verifying staged boot image...")
    progress = Progress("Verifying", len(image), verbose)
    for offset in range(0, len(image), block_size):
        expected = image[offset:offset + block_size]
        progress.update(offset, f"Verifying offset {offset} ({100 * offset // len(image)}%)")
        data = None
        for _ in range(2):
            try:
                data = device.read_boot_image_source(offset, len(expected), timeout=VERIFY_TIMEOUT)
            except (BootloaderError, TimeoutError, ValueError) as error:
                progress.message(f"  read back at offset {offset} failed ({error})")
                data = None
                continue
            if data == expected:
                break
        if data != expected:
            first = next((i for i, (a, b) in enumerate(zip(data or b"", expected, strict=False)) if a != b), 0)
            bad.append(offset + first)
            progress.message(f"  MISMATCH in block at offset {offset}, first different byte at {offset + first}")
    progress.finish()
    if bad:
        raise ValueError(
            f"staged boot image differs from the sent image in {len(bad)} block(s), first at offset {bad[0]}; "
            "transfer errors on the serial line - not written to flash, try again (smaller --max-chunk-size "
            "or --no-baud-rate-switch)"
        )
    print(f"Staged boot image verified ({len(image)} bytes)")


def program_image(
    image: bytes,
    command_buffer_size: int | None,
    connect_baud_rates: list[int],
    init_baud_rate: int | None,
    target_baud_rate: int,
    port_name: str,
    ignore_id: bool = False,
    max_chunk_size: int | None = DEFAULT_MAX_CHUNK_SIZE,
    retries: int = DEFAULT_RETRIES,
    verify: bool = True,
    verbose: bool = False,
) -> bytes | None:
    target = SimulatedTarget(target_baud_rate) if port_name.upper() == "SIM" else None
    serial: SerialDevice = SimulatedSerialDevice(target) if target is not None else PySerialDevice()
    device = BootloaderSerialDevice(ProtocolSerialDevice(serial, verbose))

    print(f"Connecting to {'simulated target' if target is not None else port_name}...")
    try:
        connect_device(serial, device, port_name, connect_baud_rates, init_baud_rate, ignore_id)

        if command_buffer_size is None:
            command_buffer_size = device.get_command_buffer_size()
        chunk_size = maximum_chunk_size(command_buffer_size)
        print(f"Target command-buffer size: {command_buffer_size} bytes")
        print(f"Maximum binary chunk size: {chunk_size} bytes")
        if max_chunk_size is not None and max_chunk_size < chunk_size:
            chunk_size = max_chunk_size
            print(f"Chunk size limited to {chunk_size} bytes (--max-chunk-size)")
        if chunk_size < 1:
            raise ValueError("command buffer is too small for an add-to-source request")

        print("Resetting target boot-image source...")
        device.reset_boot_image_source()

        if not verbose:
            print("Sending boot image...")
        progress = Progress("Sending  ", len(image), verbose)
        for offset in range(0, len(image), chunk_size):
            chunk = image[offset:offset + chunk_size]
            progress.update(offset, f"Sending chunk at offset {offset} ({len(chunk)} bytes, "
                                    f"{100 * offset // len(image)}%)")
            add_chunk_with_retry(device, offset, chunk, retries, progress)
        progress.finish()

        if verify:
            verify_boot_image_source(device, image, verbose=verbose)

        print("Writing staged boot image to target flash...")
        device.write_boot_image_to_flash()
    finally:
        serial.close_port()
    return target.flashed_image if target is not None else None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Send an Intel HEX boot image to a serial bootloader."
    )
    parser.add_argument("hex_file", type=Path, help="Intel HEX input file")
    parser.add_argument(
        "--command-buffer-size",
        type=int,
        default=None,
        help="target serial command-buffer size in bytes (default: query the target)",
    )
    parser.add_argument(
        "--connect-baud-rates",
        type=int,
        nargs="+",
        choices=(BAUD_RATE_SLOW, BAUD_RATE_FAST),
        default=[BAUD_RATE_SLOW, BAUD_RATE_FAST],
        metavar="BAUD",
        help="baud rates to try in order (default: 115200 1500000)",
    )
    parser.add_argument(
        "--init-baud-rate",
        type=int,
        choices=(BAUD_RATE_SLOW, BAUD_RATE_FAST),
        default=BAUD_RATE_FAST,
        help="baud rate to switch to after connection (default: 1500000)",
    )
    parser.add_argument(
        "--no-baud-rate-switch",
        action="store_true",
        help="keep the baud rate used to connect",
    )
    parser.add_argument(
        "--target-baud-rate",
        type=int,
        choices=(BAUD_RATE_SLOW, BAUD_RATE_FAST),
        default=BAUD_RATE_SLOW,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--port", "--port-name", dest="port_name", default="SIM",
        help="serial port name, such as COM3; use SIM for simulation (default: SIM)",
    )
    parser.add_argument(
        "--max-chunk-size",
        type=int,
        default=DEFAULT_MAX_CHUNK_SIZE,
        help=f"upper limit for the binary chunk size in bytes, 0 = as large as the command buffer allows "
        f"(default: {DEFAULT_MAX_CHUNK_SIZE})",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=DEFAULT_RETRIES,
        help=f"retries per chunk after a transfer error (default: {DEFAULT_RETRIES})",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="do not read back and compare the staged image before writing it to flash",
    )
    parser.add_argument(
        "--ignore-id",
        action="store_true",
        help=f"do not check that the target id is '{BOOTLOADER_ID}'",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="dump every frame (TX / RX), target text / log output and each chunk; "
        "without -v a progress bar is shown",
    )
    args = parser.parse_args()

    try:
        records = parse_intel_hex(args.hex_file)
        image = make_binary_boot_image(records)
        print(f"Parsed {len(records)} HEX records into {len(image)} boot-image bytes.")
        init_baud_rate = None if args.no_baud_rate_switch else args.init_baud_rate
        flashed_image = program_image(
            image,
            args.command_buffer_size,
            args.connect_baud_rates,
            init_baud_rate,
            args.target_baud_rate,
            args.port_name,
            args.ignore_id,
            args.max_chunk_size or None,
            args.retries,
            not args.no_verify,
            args.verbose,
        )
        if flashed_image is not None and flashed_image != image:
            raise ValueError("simulated target flash contents do not match the source image")
        if flashed_image is not None:
            print(f"Simulation complete: {len(flashed_image)} bytes verified in target flash.")
        else:
            print("Boot image programming complete.")
        return 0
    except (ImportError, OSError, ValueError, TimeoutError, BootloaderError) as error:
        print(f"boot_programmer: error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
