# generate_trigger_trc

Creates a PCAN trace file (`.trc`, version 2.1, multi bus) with CAN frames that fire the triggers
of a trigger specification (`TriggerSpecification*.json`). The CAN busses are taken from the
system config (`Config*.json`) the firmware was generated from.

The trace is useful to test the trigger handling of a box, e.g. by replaying it with
[can_send_trc](can_send_trc.md).

## Usage

```sh
generate_trigger_trc [-o <out.trc>] [-t ID ...] [-n COUNT] [-g MS] [--sa HEX] [--fill HEX]
                     [--negative] [-v] <TriggerSpecification.json> <Config.json>
```

| Option | Meaning |
|---|---|
| `<TriggerSpecification.json>` | Trigger specification (`Intervals[].Triggers[]`) |
| `<Config.json>` | System config with `CanBusses` and `VoiceToCan.Bus` |
| `-o`, `--output` | Output file (default: stdout) |
| `-t`, `--trigger ID ...` | Only generate the given `TriggerId`s (default: all) |
| `-n`, `--count` | Number of passes over all frames (default: 1) |
| `-g`, `--gap MS` | Time between two frames in ms (default: 1000) |
| `--sa HEX` | Value of the ID bits outside `MessageMask`, e.g. the J1939 source address (default: `0x00`) |
| `--fill HEX` | Value of the payload bytes not covered by the trigger value (default: `0xFF`) |
| `--negative` | Also write frames that must **not** fire the trigger (see below) |
| `-v`, `--verbose` | List every generated frame with bus name and trigger on stderr |
| `-h` | Show help |

The trace goes to stdout. Warnings, the `-v` listing and the summary line go to stderr, so
`generate_trigger_trc ... > triggers.trc` writes a clean trace file.

Exit code: `0` = ok, `1` = warnings (e.g. a trigger was skipped), `2` = usage or parse error.

## How the frames are built

### Bus

The `TriggerDefinition.Bus` of a trigger is looked up by `Id` in `CanBusses[]` and in
`VoiceToCan.Bus` of the config. Upper/lower case is ignored, so `BbExteriorCanFd` matches
`BBExteriorCanFd`. The TRC bus number is the number of `Hardware`, e.g. `Can4` is bus `4`.
Busses with a `DataBaudRate` get CAN FD frames (`FD`), all others get classic frames (`DT`).

### Frame (EventType `CanMessageTrigger`)

The payload follows the firmware check (`OptiScanCommon`, `CanTrigger::checkTriggerValue` /
`findMessageTriggerConfig`):

| Item | Rule |
|---|---|
| CAN ID | `MessageIdPattern & MessageMask`, the bits outside the mask are taken from `--sa`. IDs above `0x7FF` are extended IDs. |
| DLC | Always 8 (the firmware compares the message size) |
| Trigger value | `TriggerValue`, big endian, at byte `TriggerValueByteOffset` |
| Value size | Taken from the value itself, as in the firmware: `<= 0xFF` 1 byte, `<= 0xFFFF` 2, `<= 0xFFFFFF` 3, else 4 bytes. A different `TriggerValueByteLength` causes a warning. |
| Other bytes | `--fill` |

Other event types are skipped with a warning.

### Negative frames (`--negative`)

For every trigger, `--negative` adds frames that must not fire it:

| Frame | Change against the matching frame |
|---|---|
| `wrong value` | Lowest bit of the trigger value flipped (only for triggers with `TriggerValue`) |
| `wrong DLC` | 7 data bytes instead of 8 |
| `wrong id` | Lowest ID bit covered by `MessageMask` flipped |

## Example

```sh
set C=C:\Work\feature\HwGen29a\edge2-dkw19-20can-pr222\Projects\Pegasus20\Config
generate_trigger_trc --negative -v %C%\TriggerSpecificationPegasus20Gen2-0.0-2026-09-22.json %C%\ConfigPegasus20Gen2.json > triggers.trc
```

stderr (`+` = fires the trigger, `-` = must not fire it), shortened:

```text
+ VoiceToCan       1         0.000 DT 1  04600000 Rx -  8    FF FF FF FF FF FF FF FF   ; 1:VoiceToCanButton match
- VoiceToCan       2      1000.000 DT 1  04600000 Rx -  7    FF FF FF FF FF FF FF   ; 1:VoiceToCanButton wrong DLC
- VoiceToCan       3      2000.000 DT 1  04600001 Rx -  8    FF FF FF FF FF FF FF FF   ; 1:VoiceToCanButton wrong id
+ ChassisCan       4      3000.000 DT 4  10EBFF00 Rx -  8    FF FF FF 04 F9 E2 FF FF   ; 2:DTC-Rotmeldungen_SATP01T match
- ChassisCan       5      4000.000 DT 4  10EBFF00 Rx -  8    FF FF FF 04 F9 E3 FF FF   ; 2:DTC-Rotmeldungen_SATP01T wrong value
...
<stdout>: 19 frames (5 triggering + 14 non-triggering, 1x)
```

`triggers.trc`:

```text
;$FILEVERSION=2.1
;$STARTTIME=46365.4380023148
;$COLUMNS=N,O,T,B,I,d,R,L,D
...
;---+-- ------+------ +- +- --+----- +- +- +--- +- -- -- -- -- -- -- --
      1         0.000 DT 1  04600000 Rx -  8    FF FF FF FF FF FF FF FF
      2      1000.000 DT 1  04600000 Rx -  7    FF FF FF FF FF FF FF
...
```

## Notes

- The trace holds all busses in one file. [can_send_trc](can_send_trc.md) replays one trace file
  per bus, so the busses may have to be split, e.g. with `-t` and one output file per bus.
- Only the trigger condition is generated. The signals of a trigger (`Signals[]`, e.g. GPS or
  vehicle speed) are not part of the trace.
- For a `VoiceToCan` trigger the frame is built from the specification only. The VoiceToCan
  variant (`VoiceToCan.Variant`) is not checked. A V2 box starts a recording with the
  RecordStart message (`0x102`, 3 bytes), which differs from `MessageIdPattern 0x04600000`
  in the 2026-09-22 specification.
