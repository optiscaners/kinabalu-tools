"""Serial commands of the Gen2 target bootloader (FirmwareBootloaderGen2).

Layers:
    SerialDevice / PySerialDevice  - raw serial port (frame based read)
    ProtocolSerialDevice           - Base64 framing "\\n$<base64>\\r", command id check,
                                     error and log frames
    BootloaderSerialDevice         - one method per bootloader command

Reference: Boot/FirmwareBootloaderGen2/SerialCommandProcessor.{h,cpp}.
All integers are little endian (TriCore memcpy), the command id is the first uint16.
"""

import base64
import struct
import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Protocol


class CommandId(IntEnum):
    """SerialBase64CommandId (SerialCommandProcessor.h)."""
    NONE = 0x0000
    GET_PROTOCOL_VERSION = 0x0100
    GET_SOFTWARE_VERSION = 0x0200
    GET_ID = 0x0300
    GET_MODE = 0x0400
    GET_DATE_TIME = 0x0600
    LIST_BAUD_RATE = 0x1000
    SET_BAUD_RATE = 0x1100
    GET_COMMAND_BUFFER_SIZE = 0x1300
    PROGRAM_FLASH_REFLECTION = 0x1600
    LOG = 0xDD00
    ERROR = 0xEE00
    REBOOT = 0xFF00
    IS_REMOTE_ENABLED = 0x40BC
    SET_IS_REMOTE_ENABLED = 0x41BC
    RESET_BOOT_IMAGE_SOURCE = 0xB1BC
    ADD_TO_BOOT_IMAGE_SOURCE = 0xB2BC
    READ_BOOT_IMAGE_SOURCE = 0xB3BC
    GET_BOOT_IMAGE_SOURCE_SIZE = 0xB4BC
    READ_FLASH = 0xBABC
    ERASE_FLASH = 0xBBBC                # not in CFG_NO_DEBUG_CHANGE builds
    WRITE_BOOT_IMAGE_TO_FLASH = 0xBFBC  # not in CFG_NO_DEBUG_CHANGE builds


BAUD_RATE_SLOW = 115200
BAUD_RATE_FAST = 1500000

FRAME_START = b"\n"
FRAME_TYPE_BASE64 = b"$"
FRAME_END = b"\r"

BOOTLOADER_ID = "Bootloader Gen2"  # GetId answer of FirmwareBootloaderGen2 (VERSION_ID in CMakeLists.txt)

DEFAULT_TIMEOUT = 2.0
FLASH_WRITE_TIMEOUT = 120.0  # BootImager uses up to 2 minutes for flash programming


class BootloaderError(Exception):
    """The target answered with an Error frame."""

    def __init__(self, command_id: int, text: str) -> None:
        self.command_id = command_id
        self.text = text
        super().__init__(f"target error for command {_id_name(command_id)}: {text or '(no text)'}")


def _id_name(command_id: int) -> str:
    try:
        return f"{CommandId(command_id).name} (0x{command_id:04X})"
    except ValueError:
        return f"0x{command_id:04X}"


# --- framing ---------------------------------------------------------------

def encode_frame(command_id: int, data: bytes = b"") -> bytes:
    payload = struct.pack("<H", command_id) + data
    return FRAME_START + FRAME_TYPE_BASE64 + base64.b64encode(payload) + FRAME_END


def is_base64_frame(frame: bytes) -> bool:
    """True for a "\\n$<base64>\\r" frame, False for text lines of the firmware (e.g. "\\n# ...\\r")."""
    start = frame.rfind(FRAME_START + FRAME_TYPE_BASE64)
    if start < 0 or not frame.endswith(FRAME_END):
        return False
    try:
        base64.b64decode(frame[start + 2:-1], validate=True)
    except ValueError:
        return False
    return True


def decode_frame(frame: bytes) -> tuple[int, bytes]:
    """Return (command id, data) of a "\\n$<base64>\\r" frame; leading garbage is skipped."""
    start = frame.rfind(FRAME_START + FRAME_TYPE_BASE64)
    if start < 0 or not frame.endswith(FRAME_END):
        raise ValueError(f"invalid response frame {frame!r}")
    payload = base64.b64decode(frame[start + 2:-1], validate=True)
    if len(payload) < 2:
        raise ValueError("response frame has no command id")
    return struct.unpack_from("<H", payload)[0], payload[2:]


def encode_string(text: str) -> bytes:
    """String as sent by the target (base64ResponseAddString): uint16 length + bytes."""
    raw = text.encode("utf-8")
    return struct.pack("<H", len(raw)) + raw


def decode_string(data: bytes, offset: int = 0) -> tuple[str, int]:
    """Read a uint16 length prefixed string, return (text, offset after the string)."""
    if len(data) < offset + 2:
        raise ValueError("string length is missing")
    count = struct.unpack_from("<H", data, offset)[0]
    end = offset + 2 + count
    if len(data) < end:
        raise ValueError(f"string is truncated ({len(data) - offset - 2} of {count} bytes)")
    return data[offset + 2:end].decode("utf-8", "replace"), end


def maximum_chunk_size(command_buffer_size: int) -> int:
    """Largest AddToBootImageSource payload that fits into the target command buffer.

    The buffer holds the Base64 text of id (2) + offset (4) + count (4) + data.
    """
    if command_buffer_size <= 3:
        return 0
    return max(0, ((command_buffer_size - 3) // 4) * 3 - 10)


# --- serial transport --------------------------------------------------------

class SerialDevice(Protocol):
    def open_port(self, port_name: str, baud_rate: int) -> None: ...

    def close_port(self) -> None: ...

    def write_bytes(self, frame: bytes) -> None: ...

    def read_frame(self, timeout: float = DEFAULT_TIMEOUT) -> bytes: ...


class PySerialDevice:
    def __init__(self) -> None:
        try:
            import serial
        except ImportError as error:
            raise ImportError(
                "pyserial is required for a hardware COM port; install it with 'pip install pyserial'"
            ) from error
        self.serial = serial.Serial(timeout=DEFAULT_TIMEOUT)

    def open_port(self, port_name: str, baud_rate: int) -> None:
        self.serial.port = port_name
        self.serial.baudrate = baud_rate
        self.serial.open()
        self.serial.reset_input_buffer()
        print(f"Opening serial port {port_name} at {baud_rate} bps")

    def close_port(self) -> None:
        if self.serial.is_open:
            self.serial.close()

    def write_bytes(self, frame: bytes) -> None:
        written = self.serial.write(frame)
        self.serial.flush()
        if written != len(frame):
            raise OSError(f"serial write was incomplete ({written}/{len(frame)} bytes)")

    def read_frame(self, timeout: float = DEFAULT_TIMEOUT) -> bytes:
        self.serial.timeout = timeout
        response = self.serial.read_until(FRAME_END)
        if not response.endswith(FRAME_END):
            raise TimeoutError("timed out waiting for a complete serial response frame")
        return response


# --- protocol ----------------------------------------------------------------

def _shorten(text: str, limit: int = 100) -> str:
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text)} chars)"


class ProtocolSerialDevice:
    def __init__(self, serial: SerialDevice, verbose: bool = True) -> None:
        self.serial = serial
        self.verbose = verbose

    def send_receive(self, command_id: int, command_data: bytes = b"",
                     timeout: float = DEFAULT_TIMEOUT) -> bytes:
        frame = encode_frame(command_id, command_data)
        if self.verbose:
            print(f"  TX {_shorten(frame[2:-1].decode('ascii'))}")
        self.serial.write_bytes(frame)

        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"no response to {_id_name(command_id)} within {timeout} s")
            response_frame = self.serial.read_frame(remaining)
            if not is_base64_frame(response_frame):
                # debug / text output of the firmware on the same port
                if self.verbose:
                    text = response_frame.strip(b"\r\n").decode("latin-1", "replace")
                    if text:
                        print(f"  target text: {text}")
                continue
            response_id, data = decode_frame(response_frame)
            if self.verbose:
                print(f"  RX {_shorten(response_frame[response_frame.rfind(b'$') + 1:-1].decode('ascii'))}")
            if response_id == CommandId.LOG:
                if self.verbose:
                    print(f"  target log: {data.decode('latin-1', 'replace')}")
                continue
            if response_id == CommandId.ERROR:
                failed_id = struct.unpack_from("<H", data)[0] if len(data) >= 2 else command_id
                try:
                    text = decode_string(data, 2)[0] if len(data) > 2 else ""
                except ValueError:
                    text = data[2:].decode("latin-1", "replace")
                raise BootloaderError(failed_id, text)
            if response_id != command_id:
                raise ValueError(f"response id {_id_name(response_id)} does not match request {_id_name(command_id)}")
            return data


# --- bootloader commands -----------------------------------------------------

@dataclass(frozen=True)
class Version:
    numbers: tuple[int, ...]
    special: str = ""

    def __str__(self) -> str:
        text = ".".join(str(n) for n in self.numbers)
        return f"{text}-{self.special}" if self.special else text


def _parse_version(data: bytes, count: int) -> Version:
    if len(data) < 2 * count:
        raise ValueError("version response is truncated")
    numbers = struct.unpack_from(f"<{count}H", data)
    special = decode_string(data, 2 * count)[0] if len(data) > 2 * count else ""
    return Version(numbers, special)


def _expect_empty(data: bytes, command: str) -> None:
    if data:
        raise ValueError(f"{command}: unexpected response data {data.hex()}")


def _u32(data: bytes, command: str) -> int:
    if len(data) != 4:
        raise ValueError(f"{command}: expected 4 response bytes, got {len(data)}")
    return struct.unpack("<I", data)[0]


class BootloaderSerialDevice:
    def __init__(self, protocol: ProtocolSerialDevice) -> None:
        self.protocol = protocol

    # info
    def get_protocol_version(self) -> Version:
        return _parse_version(self.protocol.send_receive(CommandId.GET_PROTOCOL_VERSION), 2)

    def get_software_version(self) -> Version:
        return _parse_version(self.protocol.send_receive(CommandId.GET_SOFTWARE_VERSION), 3)

    def get_id(self) -> str:
        return decode_string(self.protocol.send_receive(CommandId.GET_ID))[0]

    def get_mode(self) -> int:
        data = self.protocol.send_receive(CommandId.GET_MODE)
        if len(data) != 1:
            raise ValueError("GetMode: expected 1 response byte")
        return data[0]

    def get_command_buffer_size(self) -> int:
        return _u32(self.protocol.send_receive(CommandId.GET_COMMAND_BUFFER_SIZE), "GetCommandBufferSize")

    # connection
    def initialize(self) -> str:
        """Connection check used after opening the port; returns the target id."""
        return self.get_id()

    def list_baud_rates(self) -> list[int]:
        data = self.protocol.send_receive(CommandId.LIST_BAUD_RATE)
        if len(data) % 4:
            raise ValueError("ListBaudRate: response length is not a multiple of 4")
        return list(struct.unpack(f"<{len(data) // 4}I", data))

    def set_baud_rate(self, baud_rate: int) -> None:
        """The target answers at the old rate and switches afterwards."""
        _expect_empty(self.protocol.send_receive(CommandId.SET_BAUD_RATE, struct.pack("<I", baud_rate)), "SetBaudRate")

    def reboot(self, boot_command_id: int | None = None, boot_command_param: int = 0) -> None:
        data = b"" if boot_command_id is None else struct.pack("<BB", boot_command_id, boot_command_param)
        _expect_empty(self.protocol.send_receive(CommandId.REBOOT, data), "Reboot")

    # boot image
    def reset_boot_image_source(self) -> None:
        _expect_empty(self.protocol.send_receive(CommandId.RESET_BOOT_IMAGE_SOURCE), "ResetBootImageSource")

    def add_to_boot_image_source(self, offset: int, chunk: bytes) -> None:
        request = struct.pack("<II", offset, len(chunk)) + chunk
        response = self.protocol.send_receive(CommandId.ADD_TO_BOOT_IMAGE_SOURCE, request)
        # the target answers the next offset (offset + count), as checked by BootImagerGen2
        next_offset = _u32(response, "AddToBootImageSource")
        if next_offset != offset + len(chunk):
            raise ValueError(
                f"AddToBootImageSource: target answered next offset {next_offset}, expected {offset + len(chunk)}"
            )

    def read_boot_image_source(self, offset: int, count: int, timeout: float = DEFAULT_TIMEOUT) -> bytes:
        """Read back staged boot image bytes; fewer bytes are returned at the end of the source."""
        response = self.protocol.send_receive(
            CommandId.READ_BOOT_IMAGE_SOURCE, struct.pack("<II", offset, count), timeout=timeout
        )
        if len(response) < 8:
            raise ValueError("ReadBootImageSource: response is truncated")
        answered_offset, answered_count = struct.unpack_from("<II", response)
        if answered_offset != offset or answered_count != count:
            raise ValueError(
                f"ReadBootImageSource: answered offset/count {answered_offset}/{answered_count}, "
                f"expected {offset}/{count}"
            )
        return response[8:]

    def get_boot_image_source_size(self) -> int:
        return _u32(self.protocol.send_receive(CommandId.GET_BOOT_IMAGE_SOURCE_SIZE), "GetBootImageSourceSize")

    def write_boot_image_to_flash(self) -> None:
        """Not available if the bootloader was built with CFG_NO_DEBUG_CHANGE."""
        self.protocol.send_receive(CommandId.WRITE_BOOT_IMAGE_TO_FLASH, timeout=FLASH_WRITE_TIMEOUT)
