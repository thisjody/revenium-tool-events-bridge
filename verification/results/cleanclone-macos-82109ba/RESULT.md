# Clean-clone walkthrough on macOS (82109ba)

Run on 2026-11-08 on macOS 26.0.1 (Apple silicon, arm64), with Python 3.11.0 and uv 0.8.9. The repository was cloned into an empty directory and checked out at 82109ba, then the README was followed command by command. The GitHub copy was still at an earlier commit, so the clone came from the local repository; the commit is the same.

| README step | Result |
|---|---|
| `pip install .` into a fresh venv | installed; `revenium-tool-events` on PATH |
| `revenium-tool-events --help` | only `tail` and `status`, as the README says |
| `status` with no state file | "no state file at ...", exit 2 |
| `tail` with `REVENIUM_METERING_API_KEY` unset | "REVENIUM_METERING_API_KEY is not set" |
| `tail` on `fixtures/adk/recipe.jsonl`, base URL `http://127.0.0.1:9` (loopback, nothing listening), then SIGTERM | each send failed with ConnectionRefusedError and was set to retry; it exited 1 s after SIGTERM, rc 0; `status` shows all 7 events queued, 0 dead-lettered; the state file is mode `-rw-------` |
| `uv run --extra test pytest -q` (the suite) | **356 passed, 1 xfailed** in 37 s (the xfail is the documented two-rotations limit) |
| the long property run (`HYPOTHESIS_PROFILE=long RTEB_PROP_EXAMPLES=20000 ...`) | started and ran; stopped by our 9-minute time limit before finishing, so no result. The 2,000-run campaign result is from Linux ([offline](../offline-92f5425/RESULT.md)) |
| collector recipe | not run: otelcol-contrib isn't installed on this Mac |

Nothing was sent to Revenium from this run.
