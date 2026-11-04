"""Command line: ``revenium-tool-events tail|once``.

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
from .store import Store


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="revenium-tool-events")
    p.add_argument(
        "mode", choices=["tail", "once"],
        help="tail: follow the file; once: read it, send everything (tool spans whose agent span "
             "is missing go unattributed), exit",
    )
    p.add_argument("--input", required=True, help="OTel Collector file exporter output (OTLP/JSON lines)")
    p.add_argument("--state", required=True, help="SQLite state file")
    p.add_argument("--dry-run", action="store_true", help="print events instead of sending them")
    p.add_argument("--max-wait-seconds", type=float, default=900.0)
    p.add_argument("--poll-seconds", type=float, default=1.0)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    sender = None
    if not args.dry_run:
        key = os.environ.get("REVENIUM_METERING_API_KEY", "").strip()
        if not key:
            print("REVENIUM_METERING_API_KEY is not set (or use --dry-run)", file=sys.stderr)
            return 2
        try:
            url = tool_events_url(os.environ.get("REVENIUM_METERING_BASE_URL"))
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
        logging.getLogger("revenium_tool_events").info("sending tool events to %s", url)
        sender = HttpSender(key, url)

    bridge = Bridge(Store(args.state), sender, Config(max_wait_seconds=args.max_wait_seconds))
    if args.mode == "once":
        bridge.process_file(args.input)
        bridge.drain()
        if args.dry_run:
            for body in bridge.store.iter_bodies(["ready"]):
                print(json.dumps(json.loads(body)))
        else:
            print(json.dumps(bridge.flush()))
        return 0

    stopping = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopping.append(True))
    bridge.run(args.input, args.poll_seconds, stop=lambda: bool(stopping))
    return 0


if __name__ == "__main__":
    sys.exit(main())
