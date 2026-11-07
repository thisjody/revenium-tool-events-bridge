"""Command line: ``revenium-tool-events tail|once|status|dead-letter``.

Reads the API key from REVENIUM_METERING_API_KEY and the address from
REVENIUM_METERING_BASE_URL (default https://api.revenium.ai), the same
variables Revenium's SDKs read.

REVENIUM_TOOL_EVENTS_DISABLED=true turns ``tail`` and ``once`` into no-ops
that exit 0 without reading the input or sending anything: the switch for the
day Revenium meters execute_tool spans itself, so the two don't double-count.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time

from .bridge import Bridge, Config
from .sender import HttpSender, tool_events_url
from .store import Store


def _status(args) -> int:
    if not os.path.exists(args.state):
        print(f"no state file at {args.state}", file=sys.stderr)
        return 2
    store = Store(args.state)
    try:
        if args.mode == "status":
            print(json.dumps(store.counts(), sort_keys=True))
            return 0
        if args.requeue or args.requeue_all:
            n, refused = store.requeue(None if args.requeue_all else args.requeue, time.time(), force=args.force)
            for tid in refused:
                print(f"refused {tid}: an earlier attempt may have landed and its retry window (23 hours, "
                      "an hour inside Revenium's 24-hour idempotency window) has passed, so a resend could "
                      "bill it twice (--force to send anyway)",
                      file=sys.stderr)
            print(json.dumps({"requeued": n, "refused": len(refused)}))
            return 0
        for row in store.dead_letters(args.limit):
            print(json.dumps(row, sort_keys=True))
        return 0
    finally:
        store.close()


def disabled() -> bool:
    return os.environ.get("REVENIUM_TOOL_EVENTS_DISABLED", "").strip().lower() in ("1", "true", "yes", "on")



def _at_least_500(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("--max-outbox takes a whole number") from None
    if n < 500:
        raise argparse.ArgumentTypeError("--max-outbox must be at least 500 (one send batch)")
    return n


def flush_all(bridge, stop=lambda: False) -> dict:
    """Flush slice after slice until nothing is due, Revenium asks to back off, or a stop.

    One flush hands back after Config.flush_seconds; ``once`` must still send everything.
    """
    total = None
    while True:
        counts = bridge.flush(stop)
        if total is None:
            total = dict(counts)
        else:
            for k, v in counts.items():
                total[k] = max(total[k], v) if k in ("retry_after", "paused") else total[k] + v
        total["more"] = counts["more"]
        if not counts["more"] or counts["paused"] or stop():
            return total

def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="revenium-tool-events")
    sub = p.add_subparsers(dest="mode", required=True)
    for mode, help_ in (
        ("tail", "follow the file"),
        ("once", "read the file, send everything (tool spans whose ancestor spans are missing go with what is known), exit"),
    ):
        sp = sub.add_parser(mode, help=help_)
        sp.add_argument("--input", required=True, help="OTel Collector file exporter output (OTLP/JSON lines)")
        sp.add_argument("--state", required=True, help="SQLite state file")
        sp.add_argument("--dry-run", action="store_true", help="once only: print events instead of sending them")
        sp.add_argument("--max-wait-seconds", type=float, default=900.0)
        sp.add_argument("--poll-seconds", type=float, default=1.0)
        sp.add_argument("--max-outbox", type=_at_least_500, default=100_000,
                        help="unsent events kept while Revenium is unreachable; beyond this the oldest are "
                             "dead-lettered (outbox_full) and can be requeued")
        sp.add_argument("--max-rps", type=float, default=100.0,
                        help="sends per second at most (Revenium allows 100 per key; 0 = no limit)")
        sp.add_argument("--skip-tool", action="append", default=[], metavar="TOOL_ID",
                        help="never send this tool (already metered by @meter_tool, meterTool or another "
                             "exporter); repeat for more")
    sp = sub.add_parser("status", help="print outbox, pending and dead-letter counts as JSON")
    sp.add_argument("--state", required=True)
    sp = sub.add_parser(
        "dead-letter",
        help="list dead-lettered events (key, HTTP status, error code, reason; no event content), "
             "or put them back in the outbox",
    )
    sp.add_argument("--state", required=True)
    sp.add_argument("--limit", type=int, default=100)
    sp.add_argument("--requeue", nargs="+", metavar="TRANSACTION_ID", help="send these again, same key and body")
    sp.add_argument("--requeue-all", action="store_true", help="send every dead-lettered event again")
    sp.add_argument("--force", action="store_true",
                    help="requeue even events that may already be stored and are past their 23-hour retry window "
                         "(a resend may bill them twice); an event still inside its window keeps it")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.mode in ("status", "dead-letter"):
        return _status(args)
    if disabled():
        logging.getLogger("revenium_tool_events").warning(
            "REVENIUM_TOOL_EVENTS_DISABLED is set; not reading the input and not sending")
        return 0

    if args.dry_run and args.mode != "once":
        print("--dry-run works with once only (tail would advance the state file without sending)", file=sys.stderr)
        return 2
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

    config = Config(max_wait_seconds=args.max_wait_seconds, max_rps=args.max_rps, max_outbox=args.max_outbox,
                    skip_tools=frozenset(args.skip_tool))
    bridge = Bridge(Store(args.state), sender, config)
    stopping = []
    previous = {}
    # once: only SIGTERM is deferred to a clean stop; Ctrl-C still interrupts at once (the state is crash-safe).
    for sig in ((signal.SIGTERM,) if args.mode == "once" else (signal.SIGINT, signal.SIGTERM)):
        try:
            previous[sig] = signal.signal(sig, lambda *_: stopping.append(True))
        except ValueError:  # not the main thread (main() called from a thread): signals stay as they are
            if args.mode != "once":
                raise
    if args.mode == "once":
        try:
            return _once(args, bridge, stopping)
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    bridge.run(args.input, args.poll_seconds, stop=lambda: bool(stopping))
    return 0


def _once(args, bridge, stopping) -> int:
    try:
        bridge.process_file(args.input)
        bridge.drain()
        if args.dry_run:
            for body in bridge.store.iter_bodies(["ready"]):
                print(json.dumps(json.loads(body)))
            return 0
        counts = flush_all(bridge, lambda: bool(stopping))
        # Prune and cap as tail does, so a cron-driven once stays bounded (--max-outbox).
        # Events over the cap go to the dead-letter table as outbox_full, counted here and
        # requeueable later; never silently.
        # Cap only when Revenium wasn't taking events, as tail does; a stopped healthy pass keeps
        # its leftovers for the next run (up to the hard ceiling).
        counts["outbox_full"] = bridge.tick(cap=bool(counts["paused"]))
        counts["unsent"] = bridge.store.counts().get("ready", 0)
        print(json.dumps(counts))
        # Anything left unsent or capped: exit 1. Unsent events go out on the next run, inside the window.
        return 1 if counts["unsent"] or counts["outbox_full"] else 0
    finally:
        bridge.close()

if __name__ == "__main__":
    sys.exit(main())
