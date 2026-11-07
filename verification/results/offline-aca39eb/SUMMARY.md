# Gate checks c, d, b/l on aca39eb (aca39eb1c3e8da3229064e50ffc1645ca986af31), 2026-11-07
All three ran via scripts/monitor/disco_fan.sh on specter-lid; shell-harness boxes, egress denied, every audit 0 exchanges.
Deps: req.in -> req.lock.txt (26 pins, hash-pinned; pytest 9.2.0, mutmut 3.8.1, hypothesis 6.170.15, jsonschema 4.26.0).
Box: Python 3.13.5, Debian glibc 2.41, wheelhouse resolved manylinux_2_40.

## c. Property (rteb-prop-aca39eb): PASS
4 shards x 500 examples x 60 steps, HYPOTHESIS_PROFILE=long, seeds 20261107-20261110, tests/test_billed_once_property.py.
2,000 passing, 0 failing, 122 invalid (34/21/41/26). No falsifying example. Job wall 71 s (shards 50-53 s), 19:05-19:07Z.

## b/l. Suite (rteb-matrix-aca39eb): PASS on 3.13 only
352 passed, 1 skipped, 1 xfailed, 0 failed, 49.6 s. Skip: tests/test_sdk_parity.py (module importorskip respx; 3 tests hidden, optional SDK-parity overlay).
XFAIL: test_gaps_load.py::test_two_rotations_inside_one_post_lose_the_middle_file (documented limit).
3.10, 3.11, 3.12 NOT RUN: the box image has only /usr/bin/python3.13 (uv present, no egress to fetch interpreters). Stack gap.

## d. Mutation (rteb-mut-aca39eb): ran clean
2,985 mutants: 2,329 killed, 646 survived, 9 timeout, 1 no tests. Score 78.0% killed/total (78.3% counting timeouts).
6 boxes x 2 children, job wall 1,521 s (25.4 min), 19:08-19:34Z. All 6 shards generated the identical mutant set (same md5 of names).
Triage of changed-line survivors: see mut/TRIAGE.md.

**Correction (added later):** "3 tests hidden" counts test functions. One of them is parametrized, so the parity overlay runs 4 tests. See ../matrix-db25a5e/RESULT.md.
