# Key check across the live runs, 2026-11-07

The load run's key-hygiene stage flagged 3 files: the old load harness's own `recon.py`, `load_supervisor.py` and its `.pyc`. The scanner was matching its own search strings (the bare prefixes `rev_mk_` and `rev_rk_`). Its RESULT.load.md also shows an unfilled `@KEYGREP@` placeholder from that old harness.

So every file from the load run and the soak runs (436 files) was checked against the two real keys. The keys were passed on stdin, and the check printed counts only. **0 files contained either key.** The two flagged source files contain only the bare prefixes.

The packaged scanner (verification/harness) ignores its own search strings in its tool files and still finds a full key anywhere under the instance.
