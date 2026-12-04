# boot_programmer

Loads a firmware image (Intel HEX) into the Gen2 bootloader (`FirmwareBootloaderGen2`) over the
serial port and writes it to the flash. The sequence is the same as in the BootImagerGen2 desktop tool.
Without `--port` the script runs against a simulated target, which is useful to check a HEX file.

## Usage

```sh
boot_programmer <hex_file> [--port <port>] [--command-buffer-size <n>]
                [--connect-baud-rates <baud> ...] [--init-baud-rate <baud>] [--no-baud-rate-switch]
```

| Option | Meaning |
|---|---|
| `<hex_file>` | Intel HEX file of the boot image (record types 00, 01, 04) |
| `--port <port>` | Serial port, e.g. `COM6`; `SIM` = simulated target (default) |
| `--command-buffer-size <n>` | Target command buffer size in bytes (default: query the target) |
| `--connect-baud-rates <baud> ...` | Baud rates tried in this order to connect (default: `115200 1500000`) |
| `--init-baud-rate <baud>` | Baud rate to switch to after connecting (default: `1500000`) |
| `--no-baud-rate-switch` | Keep the baud rate used to connect |
| `--max-chunk-size <n>` | Upper limit for the data per `AddToBootImageSource`, `0` = as large as the command buffer allows (default: 512) |
| `--retries <n>` | Retries per chunk after a transfer error (default: 3) |
| `--no-verify` | Do not read back and compare the staged image before writing it to flash |
| `--ignore-id` | Do not check that the target id is `Bootloader Gen2` |
| `-v`, `--verbose` | Dump every frame (`TX` / `RX`), target text and log output and one line per chunk; without `-v` a progress bar is shown for sending and verifying |
| `-h` | Show help |

Only 115200 and 1500000 baud are supported by the bootloader.

## Example

```sh
boot_programmer Firmware.hex                 # simulation, checks the HEX file
boot_programmer Firmware.hex --port COM6
```

```text
Parsed 258 HEX records into 5398 boot-image bytes.
Connecting to COM6...
Probing target baud rates...
Opening serial port COM6 at 115200 bps
Connected at 115200 bps, target id 'Bootloader Gen2'
Switching target baud rate to 1500000 bps...
Reconnected at 1500000 bps
Target command-buffer size: 8192 bytes
Maximum binary chunk size: 6131 bytes
Chunk size limited to 512 bytes (--max-chunk-size)
Resetting target boot-image source...
Sending boot image...
Sending   [########################################] 100% 5398/5398 bytes 12.3 KiB/s
Verifying staged boot image...
Verifying [########################################] 100% 5398/5398 bytes 40.1 KiB/s
Staged boot image verified (5398 bytes)
Writing staged boot image to target flash...
Boot image programming complete.
```

With `-v` the progress bars are replaced by one line per chunk / verify block
(`Sending chunk at offset 0 (512 bytes, 0%)`), and every frame is dumped. Retry and mismatch
messages are always shown.

## Prerequisites

- The target must run the **bootloader**, not the application. The boot switch starts it when the
  boot switch pin is active (jumper RST1 on the V2.9a board) or after a `Reboot` command with
  `EnterBootloader`. The script checks the answer of `GetId`: if it is not `Bootloader Gen2`
  (e.g. `Pegasus20Gen2` from the application), it stops before anything is sent.
- The serial port is the FTDI USB-UART of the box.
- `WriteBootImageToFlash` (and `EraseFlash`) exist only in bootloaders built **without**
  `CFG_NO_DEBUG_CHANGE`. With a `NoDebugChange` bootloader the last step fails with the target
  error `unknown command`.
- The bootloader itself cannot be loaded this way; use the debugger (miniWiggler) for that.

## Sequence

| Step | Command | Id |
|---|---|---|
| Connect, tried on every `--connect-baud-rates` | `GetId` | `0x0300` |
| Switch baud rate (answer at the old rate) | `SetBaudRate` | `0x1100` |
| Chunk size, if `--command-buffer-size` is not given | `GetCommandBufferSize` | `0x1300` |
| Clear the staging buffer | `ResetBootImageSource` | `0xB1BC` |
| Send the image in chunks, answer = next offset | `AddToBootImageSource` (offset, count, data) | `0xB2BC` |
| Re-sync after a failed chunk | `GetBootImageSourceSize` | `0xB4BC` |
| Read back and compare the staged image in 16 KB blocks (skip with `--no-verify`) | `ReadBootImageSource` (offset, count) | `0xB3BC` |
| Program the flash (timeout 120 s) | `WriteBootImageToFlash` | `0xBFBC` |

The HEX file is converted into the binary boot image format of `RecordBootImage`
(header `iRec`, version 2, followed by the records).

## Protocol

The serial commands are in `k6u/tools/bootloader_commands.py` and follow
`Boot/FirmwareBootloaderGen2/SerialCommandProcessor.{h,cpp}`:

- Frame: `\n$<base64>\r`, the payload is the command id (uint16) followed by the parameters.
- All integers are little endian; strings (id, error text, version suffix) are a uint16 length
  followed by the bytes.
- The target answers with the same command id. An `Error` frame (`0xEE00`: failed command id +
  text) is raised as an error with the text of the target; `Log` frames (`0xDD00`) are printed and skipped.
- The module also has `get_protocol_version`, `get_software_version`, `get_mode`,
  `list_baud_rates`, `get_boot_image_source_size` and `reboot` for other scripts.

## Notes

- **Chunk size:** the bootloader takes one byte per main loop pass out of its 8 KB FTDI receive
  buffer. A full size frame (6131 data bytes = 8179 characters, about 55 ms at 1.5 Mbit/s) overflows
  it when the loop stalls, e.g. while it prints its status block; the target then answers
  `invalid base64 encoded data`. Therefore the chunks are limited to 512 bytes by default.
- **Retry:** after an error or a timeout the script asks `GetBootImageSourceSize`. The bootloader only
  stores a chunk if its offset equals the current size, so the size shows whether the chunk was
  stored (only the answer was lost: continue) or not (send again).
- **Verify:** `AddToBootImageSource` has no checksum. A corrupted (not dropped) character can still
  be valid Base64, so wrong bytes are stored and `WriteBootImageToFlash` fails with
  `loading boot image failed` (record checksum). Therefore the staged image is read back and compared
  before the flash is written; on a mismatch nothing is written.
- If the verify passes and `WriteBootImageToFlash` still answers `loading boot image failed`, check
  the bootloader start messages for `getting boot image sram memory failed` (no SRAM for the image).
- With `-v`, `TX` / `RX` lines show the Base64 text of every frame, shortened to 100 characters.
- Text output of the firmware on the same port (e.g. `# create /auto/_coco`) is skipped while
  waiting for the answer; with `-v` it is printed as `target text:`, `Log` frames as `target log:`.
- The serial port is always closed at the end, also after an error.
- Tested on an Edge2 V2.9a box (Bootloader Gen2, COM port at 1.5 Mbit/s, `--max-chunk-size 512`).
