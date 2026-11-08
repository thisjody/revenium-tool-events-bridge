"""Command line: ``revenium-tool-events tail|status``.

Reads the API key from REVENIUM_METERING_API_KEY and the address from
REVENIUM_METERING_BASE_URL (default https://api.revenium.ai), the same
variables Revenium's SDKs read.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys

from .bridge import Bridge, Config
from .sender import HttpSender, tool_events_url
from .store import StateFileError, Store

POLL_SECONDS = 1.0
DEAD_LETTER_ROWS = 100


def _status(args) -> int:
    if not os.path.exists(args.state):
        print(f"no state file at {args.state}", file=sys.stderr)
        return 2
    store = Store(args.state)
    try:
        print(json.dumps(store.counts(), sort_keys=True))
        for row in store.dead_letters(DEAD_LETTER_ROWS):
            print(json.dumps(row, sort_keys=True))
        return 0
    finally:
        store.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="revenium-tool-events")
    sub = p.add_subparsers(dest="mode", required=True)
    sp = sub.add_parser("tail", help="follow the file and send its tool runs")
    sp.add_argument("--input", required=True, help="OTel Collector file exporter output (OTLP/JSON lines)")
    sp.add_argument("--state", required=True, help="SQLite state file")
    sp.add_argument("--max-wait-seconds", type=float, default=900.0,
                    help="how long a tool span waits for its agent span before it is sent without one")
    sp.add_argument("--skip-tool", action="append", default=[], metavar="TOOL_ID",
                    help="never send this tool (already metered by @meter_tool, meterTool or another "
                         "exporter); repeat for more")
    sp = sub.add_parser("status", help="print outbox, pending and dead-letter counts, then up to 100 "
                                       "dead-lettered events (key, HTTP status, error code, reason; no content)")
    sp.add_argument("--state", required=True)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.mode == "status":
            return _status(args)
        return _tail(args)
    except StateFileError as e:
        print(str(e), file=sys.stderr)
        return 2


def _tail(args) -> int:
    key = os.environ.get("REVENIUM_METERING_API_KEY", "").strip()
    if not key:
        print("REVENIUM_METERING_API_KEY is not set", file=sys.stderr)
        return 2
    try:
        url = tool_events_url(os.environ.get("REVENIUM_METERING_BASE_URL"))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    logging.getLogger("revenium_tool_events").info("sending tool events to %s", url)
    config = Config(max_wait_seconds=args.max_wait_seconds, skip_tools=frozenset(args.skip_tool))
    bridge = Bridge(Store(args.state), HttpSender(key, url), config)
    stopping = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.append(True))
    try:
        bridge.run(args.input, POLL_SECONDS, stop=lambda: bool(stopping))
    finally:
        bridge.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
