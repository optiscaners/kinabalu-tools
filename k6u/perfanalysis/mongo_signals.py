#!/usr/bin/env python3
"""Retrieve box signal data from MongoDB as CSV.

Reads the documents of <db>.<box>_data (one document per sample time "Tm",
Unix time in seconds, one field per signal) and writes one CSV line per document:

    time, Tm, <signal>, <signal>, ...

Connection (first that is given):
  --uri <mongodb://user:password@host:port/>
  environment variable K6U_MONGO_URI
  the MongoDB connection saved in VS Code (MongoDB for VS Code extension) whose
  name contains --connection (default "estino4"); the password is read from the
  VS Code secret storage (Windows only) and is not printed or stored.

Examples:
  mongo_signals --list
  mongo_signals -s "TS_T1_Seq_C\\d\\d" --from 2026-12-14T10:50 --to 2026-12-14T11:00 -o t1.csv
  mongo_signals -s TS_T1_Seq -s TS_T2_Seq --last 100
"""

import argparse
import base64
import collections
import csv
import json
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import quote_plus

DEFAULT_DB = "etruck_data"
DEFAULT_BOX = "990000002001"
DEFAULT_CONNECTION = "estino4"
URI_ENV = "K6U_MONGO_URI"
VSCODE_EXT = "mongodb.mongodb-vscode"
TIME_FIELD = "Tm"
REL_RE = re.compile(r"^-?(\d+(?:\.\d+)?)([smhd])$")
REL_UNIT = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}


# -----------------------------------------------------------------------------
# Connection from VS Code
# -----------------------------------------------------------------------------

def _dpapi_unprotect(data):
    import ctypes
    import ctypes.wintypes as wt

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    inp = Blob(len(data), ctypes.create_string_buffer(data, len(data)))
    out = Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(inp), None, None, None, None, 0,
                                                     ctypes.byref(out)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def vscode_uri(name_part):
    """Connection string of the VS Code MongoDB connection whose name contains name_part."""
    if sys.platform != "win32":
        sys.exit(f"VS Code credentials are only supported on Windows; use --uri or {URI_ENV}")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    code_dir = os.path.join(os.environ["APPDATA"], "Code")
    db_path = os.path.join(code_dir, "User", "globalStorage", "state.vscdb")
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = db.execute("select value from ItemTable where key=?", (VSCODE_EXT,)).fetchone()
        if not row:
            sys.exit("no MongoDB connections saved in VS Code")
        conns = json.loads(row[0]).get("GLOBAL_SAVED_CONNECTIONS", {})
        matches = [c for c in conns.values() if name_part.lower() in c.get("name", "").lower()]
        if len(matches) != 1:
            names = ", ".join(c.get("name", "?") for c in conns.values())
            sys.exit(f"{len(matches)} VS Code MongoDB connections match '{name_part}' (saved: {names})")
        conn = matches[0]
        uri = conn["connectionOptions"]["connectionString"]
        key = json.dumps({"extensionId": VSCODE_EXT, "key": conn["id"]}, separators=(",", ":"))
        row = db.execute("select value from ItemTable where key=?", ("secret://" + key,)).fetchone()
    finally:
        db.close()
    if not row:
        return uri  # no secret saved: connection without password
    # Electron safeStorage: "v10" + 12 byte nonce + AES-256-GCM ciphertext; key protected by DPAPI
    with open(os.path.join(code_dir, "Local State"), encoding="utf-8") as f:
        enc_key = base64.b64decode(json.load(f)["os_crypt"]["encrypted_key"])
    aes_key = _dpapi_unprotect(enc_key[len(b"DPAPI"):])
    blob = bytes(json.loads(row[0])["data"])
    secret = json.loads(AESGCM(aes_key).decrypt(blob[3:15], blob[15:], None))
    password = secret.get("password")
    if not password:
        return uri
    m = re.match(r"^(mongodb(?:\+srv)?://)([^:@/]+)@", uri)
    if not m:
        sys.exit(f"cannot insert the password into the connection string of '{conn['name']}'")
    return f"{m.group(1)}{m.group(2)}:{quote_plus(password)}@{uri[m.end():]}"


def connect(args):
    import pymongo

    uri = args.uri or os.environ.get(URI_ENV) or vscode_uri(args.connection)
    return pymongo.MongoClient(uri, serverSelectionTimeoutMS=args.timeout * 1000, tz_aware=True)


def get_collection(box=DEFAULT_BOX, db=DEFAULT_DB, uri=None, connection=DEFAULT_CONNECTION, timeout=5.0):
    """Collection <db>.<box>_data, connected as the command line does (for other scripts)."""
    args = argparse.Namespace(uri=uri, connection=connection, timeout=timeout)
    return connect(args)[db][f"{box}_data"]


# -----------------------------------------------------------------------------
# Query
# -----------------------------------------------------------------------------

def parse_time(text, now):
    """ISO time (UTC if no zone given), Unix seconds, or relative to now: 10m, 2h, 30s, 1d."""
    m = REL_RE.match(text)
    if m:
        return (now - timedelta(**{REL_UNIT[m.group(2)]: float(m.group(1))})).timestamp()
    try:
        return float(text)
    except ValueError:
        pass
    t = datetime.fromisoformat(text)
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return t.timestamp()


def signal_filter(patterns):
    if not patterns:
        return lambda name: True
    regs = [re.compile(p) for p in patterns]
    return lambda name: any(r.search(name) for r in regs)


def natural_key(name):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def fetch(col, args, wanted):
    """Documents of the time range with at least one wanted signal, sorted by time."""
    query = {}
    now = datetime.now(UTC)
    if args.time_from or args.time_to:
        query[TIME_FIELD] = {}
        if args.time_from:
            query[TIME_FIELD]["$gte"] = parse_time(args.time_from, now)
        if args.time_to:
            query[TIME_FIELD]["$lt"] = parse_time(args.time_to, now)
    cursor = col.find(query, {"_id": 0}).sort(TIME_FIELD, -1 if args.last else 1)
    docs = []
    for d in cursor:
        if any(k != TIME_FIELD and wanted(k) for k in d):
            docs.append(d)
            if args.last and len(docs) >= args.last:
                break
    cursor.close()
    if args.last:
        docs.reverse()
    return docs


def fmt_time(tm):
    return datetime.fromtimestamp(tm, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------

def parse_args():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-s", "--signal", action="append", metavar="REGEX",
                    help="signal name regex (re.search), may be repeated (default: all signals)")
    ap.add_argument("--from", dest="time_from", metavar="TIME",
                    help="first sample time: ISO (UTC if no zone), Unix seconds, or relative (10m, 2h)")
    ap.add_argument("--to", dest="time_to", metavar="TIME", help="end time (exclusive), same formats as --from")
    ap.add_argument("-n", "--last", type=int, metavar="N", help="only the last N documents of the time range")
    ap.add_argument("-l", "--list", action="store_true", help="list the signal names with sample counts")
    ap.add_argument("-o", "--out", help="output CSV file (default: stdout)")
    ap.add_argument("-d", "--sep", default=",", help="column separator (default: ',')")
    ap.add_argument("--box", default=DEFAULT_BOX, help=f"box serial, collection <box>_data (default: {DEFAULT_BOX})")
    ap.add_argument("--collection", help="collection name (overrides --box)")
    ap.add_argument("--db", default=DEFAULT_DB, help=f"database (default: {DEFAULT_DB})")
    ap.add_argument("--uri", help=f"MongoDB connection string (default: ${URI_ENV} or VS Code connection)")
    ap.add_argument("-c", "--connection", default=DEFAULT_CONNECTION,
                    help=f"part of the VS Code connection name (default: {DEFAULT_CONNECTION})")
    ap.add_argument("--timeout", type=float, default=5, help="server selection timeout in s (default: 5)")
    return ap.parse_args()


def main():
    args = parse_args()
    client = connect(args)
    col = client[args.db][args.collection or f"{args.box}_data"]
    wanted = signal_filter(args.signal)
    docs = fetch(col, args, wanted)

    counts = collections.Counter(k for d in docs for k in d if k != TIME_FIELD and wanted(k))
    signals = sorted(counts, key=natural_key)
    if args.list:
        for s in signals:
            print(f"{s}{args.sep}{counts[s]}")
        print(f"{len(signals)} signals, {len(docs)} documents", file=sys.stderr)
        return

    out = open(args.out, "w", newline="", encoding="utf-8") if args.out else sys.stdout
    try:
        w = csv.writer(out, delimiter=args.sep, lineterminator="\n")
        w.writerow(["time", TIME_FIELD, *signals])
        for d in docs:
            w.writerow([fmt_time(d[TIME_FIELD]), f"{d[TIME_FIELD]:.3f}", *(d.get(s, "") for s in signals)])
    finally:
        if out is not sys.stdout:
            out.close()
    print(f"{len(docs)} rows, {len(signals)} signals" + (f" -> {args.out}" if args.out else ""), file=sys.stderr)


if __name__ == "__main__":
    main()
