"""
generate_trigger_trc.py - creates a PEAK TRC trace file (version 2.1, multi bus)
with CAN frames that fire the triggers of a trigger specification JSON file.

Usage:

    python generate_trigger_trc.py <TriggerSpecification.json> <SystemConfig.json>
                                   [-o out.trc] [-t ID ...] [-n COUNT] [-g MS]
                                   [--sa HEX] [--fill HEX] [--negative] [-v]

    -o          output file (default: stdout, messages go to stderr)
    -t          only generate the given TriggerIds (default: all)
    -n          number of frames per trigger (default: 1)
    -g          gap between two frames in ms (default: 1000)
    --sa        value for the ID bits not covered by MessageMask, e.g. the J1939
                source address (default: 0x00)
    --fill      value of the payload bytes not covered by the trigger value
                (default: 0xFF)
    --negative  additionally write frames that must NOT fire the trigger
                (wrong trigger value, wrong DLC, wrong ID)
    -v          print every generated frame

The bus of a trigger ("TriggerDefinition.Bus") is looked up by its Id in
"CanBusses" and "VoiceToCan.Bus" of the system config; the TRC bus number is the
number of its "Hardware" (Can4 -> bus 4). Busses with "DataBaudRate" get CAN FD
frames (type FD), the others classic frames (type DT).

Payload rules follow the firmware (OptiScanCommon CanTrigger::checkTriggerValue):
  - masked message id must equal MessageIdPattern
  - DLC must be 8
  - the trigger value is read big endian at TriggerValueByteOffset, its size is
    derived from the value itself (<=0xFF: 1 byte, <=0xFFFF: 2, <=0xFFFFFF: 3, else 4)
    - a differing TriggerValueByteLength is reported as warning.

Exit code: 0 = ok, 1 = warnings, 2 = usage / parse error.
"""

# == modules ==
import argparse
import datetime
import json
import sys
from pathlib import Path

# == globals ==

TRIGGER_DLC = 8
CAN_STD_ID_MAX = 0x7FF
# TRC $STARTTIME: days since 1899-12-30 (OLE automation date)
OLE_EPOCH = datetime.datetime(1899, 12, 30, tzinfo=datetime.timezone.utc)


# == functions ==

def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def collect_busses(config):
    """Returns {bus id (lower case): {"id", "number", "fd"}}."""
    busses = list(config.get("CanBusses", []))
    voice = config.get("VoiceToCan", {}).get("Bus")
    if voice:
        busses.append(voice)
    result = {}
    for bus in busses:
        hw = bus.get("Hardware", "")
        if not hw.lower().startswith("can") or not hw[3:].isdigit():
            raise ValueError(f"unexpected Hardware '{hw}' for bus '{bus.get('Id')}'")
        result[bus["Id"].lower()] = {
            "id": bus["Id"],
            "number": int(hw[3:]),
            "fd": "DataBaudRate" in bus,
        }
    return result


def value_byte_size(value):
    """Byte size of a trigger value, as CanTrigger::getTriggerCodeBitSize() / 8."""
    if value <= 0xFF:
        return 1
    if value <= 0xFFFF:
        return 2
    if value <= 0xFFFFFF:
        return 3
    return 4


def collect_triggers(spec):
    triggers = []
    for interval in spec.get("Intervals", []):
        triggers.extend(interval.get("Triggers", []))
    return triggers


def build_frames(trigger, args, warnings):
    """Returns a list of (comment, can_id, extended, data, should_fire)."""
    name = f"{trigger['TriggerId']}:{trigger['TriggerName']}"
    if trigger.get("EventType") != "CanMessageTrigger":
        warnings.append(f"{name}: EventType '{trigger.get('EventType')}' not supported, skipped")
        return []

    tdef = trigger["TriggerDefinition"]
    pattern = tdef["MessageIdPattern"]
    mask = tdef.get("MessageMask", 0xFFFFFFFF)
    if pattern & ~mask & 0xFFFFFFFF:
        warnings.append(f"{name}: MessageIdPattern 0x{pattern:X} has bits outside MessageMask 0x{mask:X}")
    can_id = (pattern & mask) | (args.sa & ~mask & 0x1FFFFFFF)
    extended = can_id > CAN_STD_ID_MAX

    data = bytearray([args.fill] * TRIGGER_DLC)
    value = tdef.get("TriggerValue")
    if value is not None:
        offset = tdef.get("TriggerValueByteOffset", 0)
        size = value_byte_size(value)
        length = tdef.get("TriggerValueByteLength")
        if length is not None and length != size:
            warnings.append(f"{name}: TriggerValueByteLength {length} differs from size of "
                            f"TriggerValue 0x{value:X} ({size} byte), firmware uses {size}")
        if offset + size > TRIGGER_DLC:
            warnings.append(f"{name}: trigger value at byte {offset} (+{size}) exceeds DLC {TRIGGER_DLC}, skipped")
            return []
        data[offset:offset + size] = value.to_bytes(size, "big")

    frames = [(f"{name} match", can_id, extended, bytes(data), True)]

    if args.negative:
        if value is not None:
            bad = bytearray(data)
            bad[offset + size - 1] ^= 0x01
            frames.append((f"{name} wrong value", can_id, extended, bytes(bad), False))
        frames.append((f"{name} wrong DLC", can_id, extended, bytes(data[:TRIGGER_DLC - 1]), False))
        # flip the lowest bit covered by the mask
        low_bit = mask & -mask
        if low_bit:
            frames.append((f"{name} wrong id", can_id ^ low_bit, extended, bytes(data), False))
    return frames


def trc_header(start, file_name):
    ole_days = (start - OLE_EPOCH).total_seconds() / 86400.0
    local = start.astimezone()
    return [
        ";$FILEVERSION=2.1",
        f";$STARTTIME={ole_days:.10f}",
        ";$COLUMNS=N,O,T,B,I,d,R,L,D",
        ";",
        f";   {file_name}",
        f";   Start time: {local.strftime('%d.%m.%Y %H:%M:%S')}.{local.microsecond // 1000:03d}.0",
        ";   Generated by generate_trigger_trc.py",
        ";-------------------------------------------------------------------------------",
        ";   Message   Time    Type    ID     Rx/Tx",
        ";   Number    Offset  |  Bus  [hex]  |  Reserved",
        ";   |         [ms]    |  |    |      |  |  Data Length Code",
        ";   |         |       |  |    |      |  |  |    Data [hex] ...",
        ";   |         |       |  |    |      |  |  |    |",
        ";---+-- ------+------ +- +- --+----- +- +- +--- +- -- -- -- -- -- -- --",
    ]


def trc_line(number, offset_ms, fd, bus_number, can_id, extended, data):
    id_text = f"{can_id:08X}" if extended else f"{can_id:04X}"
    data_text = " ".join(f"{b:02X}" for b in data)
    return (f"{number:7d} {offset_ms:13.3f} {'FD' if fd else 'DT'} {bus_number:<2d} "
            f"{id_text:>8s} Rx -  {len(data):<2d}   {data_text}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("spec", type=Path, help="trigger specification JSON")
    parser.add_argument("config", type=Path, help="system config JSON (CanBusses)")
    parser.add_argument("-o", "--output", type=Path)
    parser.add_argument("-t", "--trigger", type=int, nargs="+", metavar="ID")
    parser.add_argument("-n", "--count", type=int, default=1)
    parser.add_argument("-g", "--gap", type=float, default=1000.0, metavar="MS")
    parser.add_argument("--sa", type=lambda s: int(s, 0), default=0x00)
    parser.add_argument("--fill", type=lambda s: int(s, 0), default=0xFF)
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    try:
        spec = load_json(args.spec)
        busses = collect_busses(load_json(args.config))
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    triggers = collect_triggers(spec)
    if args.trigger:
        unknown = set(args.trigger) - {t["TriggerId"] for t in triggers}
        if unknown:
            print(f"error: unknown TriggerId(s): {sorted(unknown)}", file=sys.stderr)
            return 2
        triggers = [t for t in triggers if t["TriggerId"] in args.trigger]

    warnings = []
    jobs = []  # (comment, bus, can_id, extended, data, should_fire)
    for trigger in triggers:
        bus_id = trigger.get("TriggerDefinition", {}).get("Bus", "")
        bus = busses.get(bus_id.lower())
        if bus is None:
            warnings.append(f"{trigger['TriggerId']}:{trigger['TriggerName']}: "
                            f"bus '{bus_id}' not found in config, skipped")
            continue
        for frame in build_frames(trigger, args, warnings):
            jobs.append((frame[0], bus) + frame[1:])

    output = args.output
    start = datetime.datetime.now(datetime.timezone.utc)
    lines = trc_header(start, output.name if output else args.spec.with_suffix(".trc").name)
    number = 1
    offset = 0.0
    for _ in range(args.count):
        for comment, bus, can_id, extended, data, should_fire in jobs:
            line = trc_line(number, offset, bus["fd"], bus["number"], can_id, extended, data)
            lines.append(line)
            if args.verbose:
                mark = "+" if should_fire else "-"
                print(f"{mark} {bus['id']:<16s} {line.strip()}   ; {comment}", file=sys.stderr)
            number += 1
            offset += args.gap

    text = "\n".join(lines) + "\n"
    if output:
        output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
        sys.stdout.flush()

    for w in warnings:
        print(f"warning: {w}", file=sys.stderr)
    fire = sum(1 for j in jobs if j[5])
    print(f"{output or '<stdout>'}: {number - 1} frames ({fire} triggering + {len(jobs) - fire} non-triggering, "
          f"{args.count}x)", file=sys.stderr)
    return 1 if warnings else 0


if __name__ == "__main__":
    sys.exit(main())
