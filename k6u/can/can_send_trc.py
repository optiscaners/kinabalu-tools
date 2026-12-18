"""
Replay CAN trace files from a JSON configuration.

Usage:
    can_send_trc -c <config_file.json> [-i|--interactive] [-r|--rpt <n>] [--tx-log <file.csv>] <profile1|file.trc> [profile2|file.trc ...]

Options:
    -h, --help          Show this help text.
    -c, --config        Path to the JSON configuration file.
    -i, --interactive   Pause after each frame and wait for Enter.    
    -P, --list-profiles Show profiles defined in config file and exit
    -r, --rpt           Repeat the replay <n> times (default: 1)
    --tx-log <file.csv> Write the transmit time of every frame (PC time after send()) to a CSV file:
                        replay, index, bus, id, seq (bytes 0..3 little endian), trc_ms, tx_unix, tx_time

Profiles are defined in the config file. A profile maps to a list of
hardware names (or the string "all"). The built-in profile "all" selects
every bus in the config file. Each bus in "CanBusses" can also be selected
by its "Hardware" name or its "Id" (a profile of the same name takes priority).

If an argument is an existing .trc file, it is not a profile: that trace is
replayed instead of the trace configured in the config file. If only .trc
files are given, all busses are selected.

The script loads a trace file, configures the selected CAN busses, and sends
messages with the timing recorded in the trace.
"""

import can
import csv
import getopt
import json
import logging
import os
import random
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

from k6u.can import can_bus_setup

logging.getLogger()

# === Defaults ===
DEFAULT_CONFIG_FILE = "examples/cansendtrc_config.json"
DEFAULT_TRC_FILE_PATH = "."

class CanTrcTx:
    def __init__(self, pcan_channels=("PCAN_USBBUS1", "PCAN_USBBUS2")):
        self.bus1 = None
        self.bus2 = None
        self.pcan_channels = pcan_channels
        self.is_remote_frame = False
        self.total_send_count = 1
        self.current_frame_count = 0
        # (index, message, PC time after send) of the last replay, see --tx-log
        self.tx_times = []

    def start_busses(self, nominalBitrate, dataBitrate=None, tx_self_ack=True):
        """bus1 sends; on Windows bus2 is opened on the second PCAN channel (e.g. to ACK frames).
        On Linux only one bus is used (presume-ack on)."""
        tx_self_ack=False
        self.bus1 = can_bus_setup.start_bus(self.pcan_channels[0], nominalBitrate, dataBitrate, tx_self_ack)
        if sys.platform == "win32" or len(self.pcan_channels) > 1:
            try:
                self.bus2 = can_bus_setup.start_bus(self.pcan_channels[1], nominalBitrate, dataBitrate, tx_self_ack)
            except can.CanError as e:
                self.bus2 = None
                print(f"WARNING: cannot open second channel {self.pcan_channels[1]}, sending on {self.pcan_channels[0]} only ({e})")

    def stop_busses(self):
        can_bus_setup.stop_bus(self.bus1)
        can_bus_setup.stop_bus(self.bus2)
        self.bus1 = None
        self.bus2 = None

    def read_trc_file(self, fn):
        mlist = list(can.TRCReader(fn))
        for msg in mlist:
            # python-can's TRCReader (v2.x) stores the DLC code (0..15) in msg.dlc, but
            # can.Message.dlc and the bus send() expect the length in bytes. Without this a
            # 64 byte FD frame (DLC 15) is sent with length 15 -> 16 bytes on the bus.
            if msg.is_fd:
                msg.dlc = can.util.dlc2len(msg.dlc)
            if len(msg.data) != msg.dlc and not msg.is_remote_frame:
                raise ValueError(f"{fn}: frame id 0x{msg.arbitration_id:X}: "
                                 f"{len(msg.data)} data bytes, length {msg.dlc}")
        return mlist

    def replay_messages(self, messages, interactive = False):
        last_ts = None
        delay = 0.01
        t0 = time.time()
        m_first = messages[0]
        m_last = messages[-1]
        interactive_count = 0
        self.tx_times = []
        print(f"is_remote_frame: {self.is_remote_frame} {self.bus1.protocol}")
        for i, msg in enumerate(messages):
            try:
                msg.is_remote_frame = self.is_remote_frame                
                if last_ts == None:
                    last_ts = msg.timestamp
                else:
                    delay = msg.timestamp - last_ts
                    last_ts = msg.timestamp
                    #delay = 0
                    if delay > 0:
                        time.sleep(delay)
                    else: 
                        delay = 0.01
                if interactive:
                    if interactive_count > 0:
                        interactive_count -= 1
                    elif interactive_count == 0:
                        print(msg)
                        tmp = input(f"Enter to send frame[{i}] len={len(msg.data)} {msg.data[:8]} ...>:") 
                        try:
                            interactive_count = int(tmp)-1
                        except ValueError:
                            interactive_count = 0
                    print(f"\nTotal {self.total_send_count: 8d}  Frame[{i}]: {msg}")
                else:
                    print(f"Total {self.total_send_count: 8d} Frame[{i}] len={len(msg.data)}\r", end="")
                self.bus1.send(msg, timeout=delay)
                self.tx_times.append((i, msg, time.time()))
                self.total_send_count += 1
                self.current_frame_count = i
            except can.CanError as e:
                print(f"Sendefehler: frame:{i} error: {e}")
                traceback.print_exc()
        t1 = time.time()            
        utc0 = datetime.fromtimestamp(t0, timezone.utc).isoformat(timespec="milliseconds")
        utc1 = datetime.fromtimestamp(t1, timezone.utc).isoformat(timespec="milliseconds")
        print(f"real duration: {t1 - t0}s t0: {utc0} t1: {utc1}")
        print(f"first: {m_first}")
        print(f"last: {m_last}")

    def replay_random_messages(self, iterations = 100, len = 64, interactive = False):
        msg = can.Message(is_extended_id=True, is_rx=False, is_remote_frame=self.is_remote_frame, channel=1)
        msg.dlc = len
        voicepacket_id = 0
        t0 = time.time()            
        tx_err = 0

        is_fd = self.bus1.protocol in (can.CanProtocol.CAN_FD, can.CanProtocol.CAN_FD_NON_ISO)
        if is_fd: 
            len = 64
        else:
            len = 8
        for i in range(iterations):
            msg.arbitration_id = 0x01 #voicepacket_id+i
            #msg.arbitration_id = random.randrange(1,0xffffff)
            msg.data = random.randbytes(len)            
            time.sleep(0.1)
            try:
                self.bus1.send(msg)
            except Exception as e :
                tx_err += 1
                print(f"TxErr: {tx_err} {e}")
                time.sleep(0.1)
            if i % 25 == 0:
                print(f".", end="")
                #print(f"frames: {i}\r", end="")
        t1 = time.time()            
        print(f"real duration: {t1 - t0}s")

TX_LOG_HEADER = ["replay", "index", "bus", "id", "seq", "trc_ms", "tx_unix", "tx_time"]


def write_tx_log(path, tx_times, replay, bus_name, first_trc_ts, append):
    """Append the transmit times of one replay to the --tx-log CSV file."""
    with open(path, "a" if append else "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        if not append:
            w.writerow(TX_LOG_HEADER)
        for i, msg, t in tx_times:
            seq = int.from_bytes(bytes(msg.data[0:4]), "little") if len(msg.data) >= 4 else ""
            trc_ms = (msg.timestamp - first_trc_ts) * 1000.0
            utc = datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="microseconds")
            w.writerow([replay, i, bus_name, f"0x{msg.arbitration_id:X}", seq, f"{trc_ms:.3f}", f"{t:.6f}", utc])


def load_config_json(fn):
    rv = {}
    with open(fn) as f:
        rv = json.loads(f.read())
        print(f"loaded configfile: {fn}")
    return rv

def select_busses(profiles, names):
    """Return the list of hardware names selected by the given profiles, or "all"."""
    selected = []
    for name in names:
        if name in profiles:
            busses = profiles[name]
        elif name == "all":
            busses = "all"
        else:
            print(f"Error: unknown profile '{name}', available: {', '.join(profiles) or '-'}")
            sys.exit(1)
        if busses == "all":
            return "all"
        selected += [busses] if isinstance(busses, str) else list(busses)
    return selected

def parse_args():
    cfg = {
        "arguments": [],
        "busses": [],
        "config_file": DEFAULT_CONFIG_FILE,
        "interactive": False,
        "list_profiles_and_exit" : False,
        "profiles": {},
        "selected_busses": "all",
        "trc_file_path": DEFAULT_TRC_FILE_PATH,
        "trc_file": None,
        "trc_override": [],
        "rpt_cnt" : 1,
        "replay_randmsg": 0,
        "tx_log": None
    }
    print(f"sys.argv: {sys.argv}")
    opts, args = getopt.getopt(sys.argv[1:], "hc:iPr:", ["help", "config=", "interactive", "list-profiles", "rpt=", "replay_randmsg=", "tx-log="])
    
    for o, v in opts:
        if o in ("-h", "--help"):
            print(__doc__)
            sys.exit(0)
        elif o in ("-c", "--config"):
            cfg["config_file"] = v
        elif o in ("-i", "--interactive"):
            cfg["interactive"] = True
        elif o in ("-P", "--list-profiles"):
            cfg["list_profiles_and_exit"] = True
        elif o in ("-r", "--rpt"):
            if int(v) < 1:
                print(f"Option {o} : {int(v)} - invalid value, skip option and keep old value {cfg['rpt_cnt']}")
            else:
                cfg["rpt_cnt"] = int(v)
        elif o in ("--replay_randmsg"):
            cfg["replay_randmsg"] = True
        elif o == "--tx-log":
            cfg["tx_log"] = v
            
    
    cfg["arguments"] = args

    config_data = load_config_json(cfg["config_file"])
    cfg["trc_file_path"] = config_data.get("TrcDir", DEFAULT_TRC_FILE_PATH)
    cfg["profiles"] = config_data.get("Profiles", {})
    cfg["busses"] = config_data.get("CanBusses", [])
    cfg["trc_file"] = config_data.get("TrcFile", None)
    # each bus is also a profile by its "Hardware" name and its "Id"; explicit profiles win
    for bus in cfg["busses"]:
        for name in (bus.get("Hardware"), bus.get("Id")):
            if name is not None:
                cfg["profiles"].setdefault(str(name), [bus["Hardware"]])

    if cfg["list_profiles_and_exit"]:
        cnt = 0
        r = ""
        for k,v in cfg["profiles"].items():
            print(f"{r:>}{cnt:>2d} {k} : {v}")
            cnt += 1
        sys.exit(0)

    if len(args) < 1:
        print("Error: No profile given\n")
        print(__doc__)
        sys.exit(1)
    profile_names = []
    for a in args:
        if Path(a).is_file() and Path(a).suffix.lower() == ".trc":
            cfg["trc_override"].append(Path(a))
        else:
            profile_names.append(a)
    cfg["selected_busses"] = select_busses(cfg["profiles"], profile_names or ["all"])
    print(cfg)
    return cfg

def main():
    try:        
        if can_bus_setup._is_linux():
            cantrx = CanTrcTx(("can0", "can1"))
        else:
            cantrx = CanTrcTx(("PCAN_USBBUS1", "PCAN_USBBUS2"))
        cfg = parse_args()
        tx_replay = 0
        for rpt in range(cfg["rpt_cnt"]):
            for bus in cfg["busses"]:
                hw = bus["Hardware"]
                bus_id = bus["Id"]
                nominalBitrate = bus["BaudRate"]
                dataBitrate = bus.get("DataBaudRate", None)
                trcfile = cfg.get("trc_file") or bus.get("TrcFile")
                if hw in cfg["selected_busses"] or cfg["selected_busses"] == "all":
                    trcfns = cfg["trc_override"] or [Path(cfg["trc_file_path"]) / trcfile]
                    trcfn = trcfns[0]
                    try:
                        print(f"\nTesting[{rpt}]: {hw} {bus_id} {nominalBitrate} {dataBitrate}")
                        cantrx.start_busses(nominalBitrate=nominalBitrate, dataBitrate=dataBitrate)
                        for trcfn in trcfns:
                            print(f"Load {trcfn}")
                            messages = cantrx.read_trc_file(trcfn)
                            print(f"==>: {hw} {bus_id} {os.path.basename(trcfn)}: {len(messages)}")
                            if cfg["replay_randmsg"]:
                                cantrx.replay_random_messages(iterations = 10000, len = 64, interactive=cfg["interactive"])
                            else:
                                cantrx.replay_messages(messages=messages, interactive=cfg["interactive"])
                                if cfg["tx_log"] and cantrx.tx_times:
                                    write_tx_log(cfg["tx_log"], cantrx.tx_times, tx_replay, hw,
                                                 messages[0].timestamp, tx_replay > 0)
                                    print(f"tx log: {len(cantrx.tx_times)} frames -> {cfg['tx_log']}")
                                    tx_replay += 1
                    except can.CanInitializationError as e:
                        print(f"ERROR: {hw}: {e}")
                    except Exception as e:
                        print(f"ERROR: {e} rpt: {rpt} {bus} trc: {trcfn} frm_idx: {cantrx.current_frame_count} total:{cantrx.total_send_count}")
                        traceback.print_exc()
                    finally:
                        cantrx.stop_busses()

    except KeyboardInterrupt:
        print(f"\n ==== \n User Abort w/ Ctrl-c : Total Frames: {cantrx.total_send_count}\n ==== ")
    finally:
        cantrx.stop_busses()

if __name__ == "__main__":
    main()
    print("exit")
