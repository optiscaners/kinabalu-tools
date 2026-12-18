# kinabalu-tools documentation

| Tool | Purpose |
|---|---|
| [can_send_trc](can_send_trc.md) | Replay CAN trace files (`.trc`) on PCAN hardware |
| [voice_to_can](voice_to_can.md) | Send a wave file as a stream of CAN frames |
| [raspi_can_relais](raspi_can_relais.md) | Switch CAN line and KL15/KL30 relays via Raspberry Pi GPIO |
| [lin_send_ldf](lin_send_ldf.md) | Send LIN frames from an LDF file on PEAK PLIN hardware |
| [firmware_duplicates](firmware_duplicates.md) | Report copied/modified source files across a firmware tree |
| [box_status](box_status.md) | Monitor the MQTT online status of boxes (htop-like view) |
| [task_monitor](task_monitor.md) | Decode task monitor dumps (watchdog state, log id call stack) |
| [analyze_emmc](analyze_emmc.md) | List, delete, download (zip) or upload (directory / zip) files of the Edge2 box file system (eMMC) via serial port |
| [analyze_serial_log](analyze_serial_log.md) | Message and match rates per second of the CAN / LIN counters in a box serial log |
| [serial_log_with_ts](serial_log_with_ts.md) | Log a serial port to a file with a PC time stamp on every line |
| [boot_programmer](boot_programmer.md) | Load a firmware image (Intel HEX) into the Gen2 bootloader via serial port |
| [generate_trigger_trc](generate_trigger_trc.md) | Create a `.trc` trace with CAN frames that fire the triggers of a trigger specification |
| [convert_blf_to_trc](convert_blf_to_trc.md) | Convert a Vector BLF log (`.blf`) into a `.trc` trace for replay with can_send_trc |
| [evaluate_signal_results](evaluate_signal_results.md) | Summarize a signal test result CSV per channel / frequency and over all channels |
| [analyze_core0_load](analyze_core0_load.md) | Core0 load (min / mean / max of `Core0DebugCount`) per box serial log, CAN idle and active |
| [mongo_signals](mongo_signals.md) | Retrieve box signal data from MongoDB as CSV (credentials from VS Code) |
| [blf_timing](blf_timing.md) | Timestamp accuracy of a box BLF on a parallel test bus: spread between channels, interval error, lost frames |
| [can_frame_time](can_frame_time.md) | Duration of a CAN / CAN FD frame on the bus per DLC for a nominal and data bit rate |
| [ts_timing](ts_timing.md) | Timing of the box time series: record time against the receive (BLF) and transmit (PC) time of the frame, jitter |
| [run_perf_test](run_perf_test.md) | Run one test session: serial log, TRC replay, Core0 load and MongoDB signal export into a result folder |

See also [development.md](development.md) for setup, linting and project layout.
