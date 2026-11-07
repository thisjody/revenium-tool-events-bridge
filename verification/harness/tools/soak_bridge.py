"""Run the bridge's own CLI unchanged, recording each POST's outcome.

The repo is not modified: this wraps HttpSender.send from outside and appends
one line per attempt to $SOAK_SENDS: time, transactionId, HTTP status, outcome,
error code. Never headers, never the body, never the key.
Usage: python -I soak_bridge.py <bridge src dir> <cli args...>
"""
import json
import os
import sys
import time

sys.path.insert(0, sys.argv[1])
from revenium_tool_events import cli, sender  # noqa: E402

_path = os.environ.pop("SOAK_SENDS")
_out = open(_path, "a", buffering=1)
_orig = sender.HttpSender.send


def send(self, transaction_id, body):
    t0 = time.time()
    r = _orig(self, transaction_id, body)
    _out.write(json.dumps({"t": t0, "dt": round(time.time() - t0, 4), "tid": transaction_id,
                           "status": r.status, "outcome": r.outcome, "code": r.code, "pid": os.getpid()}) + "\n")
    return r


sender.HttpSender.send = send
sys.exit(cli.main(sys.argv[2:]))
