# Suite on Linux, every supported Python (db25a5e, 2026-11-07)

Linux x86_64 (Debian 12), uv 0.13.6, from `git archive db25a5e`. The README's two test commands, under each Python version `requires-python` allows:

| Python | `uv run --extra test pytest -q` | `uv run --extra test --with revenium-python-sdk --with respx python -m pytest -q` |
|---|---|---|
| 3.10 | 356 passed, 1 skipped, 1 xfailed (69.7 s) | 360 passed, 1 xfailed (67.9 s) |
| 3.11 | 356 passed, 1 skipped, 1 xfailed (66.2 s) | 360 passed, 1 xfailed (66.0 s) |
| 3.12 | 356 passed, 1 skipped, 1 xfailed (68.9 s) | 360 passed, 1 xfailed (71.1 s) |
| 3.13 | 356 passed, 1 skipped, 1 xfailed (79.8 s) | 360 passed, 1 xfailed (81.4 s) |

- **The 1 skip:** `tests/test_sdk_parity.py` skips when `respx` isn't installed. The second command installs it, and those 4 tests then pass.
- **The 1 xfail:** `test_gaps_load.py::test_two_rotations_inside_one_post_lose_the_middle_file`, a documented limit.
- **Python 3.13 in a sandbox:** the same suite also ran in an isolated sandbox with egress denied, on aca39eb (same src): 352 passed, 1 skipped, 1 xfailed, before the 4 requeue tests were added.
