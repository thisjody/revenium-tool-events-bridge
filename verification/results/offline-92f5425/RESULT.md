# Offline checks on the 0.2.0 runtime (src identical from 0597bbf through 578a981)

Every job ran on specter-lid. The Discobox jobs ran in sandboxes with egress denied (Python 3.13). The host matrix ran on the lid host under uv, because the sandbox image has only 3.13.

| Check | Sha | Job | Result |
|---|---|---|---|
| Suite (sandbox, 3.13) | 92f5425 | rteb-matrix-92f5425 | PASS |
| Suite, all tests together (sandbox, 3.13) | ba4febc | rteb-matrix-ba4febc | PASS: 356 passed, 1 xfailed |
| Suite (host, 3.10 / 3.11 / 3.12 / 3.13) | 92f5425 | rteb-hostmatrix-92f5425 | PASS on all four (335 passed, 1 xfailed each) |
| Suite (host, 3.10 / 3.11 / 3.12 / 3.13), all tests | f7da8b6 | rteb-hostmatrix-f7da8b6 | PASS: 356 passed, 1 xfailed on each |
| Stateful property test, 4 shards × 500 examples × 60 steps | 92f5425 | rteb-prop-92f5425 | PASS: 4/4 shards, no falsifying example |
| Mutation, src/revenium_tool_events/, 3 shards × 2 | 92f5425 | rteb-mut-92f5425 | 2,474 mutants: 1,921 killed (77.6%), 546 survived, 6 timeout, 1 no tests. Triage in [../mutation-92f5425/TRIAGE.md](../mutation-92f5425/TRIAGE.md) |
| Kill check, 33 targeted survivors | 6e270c9 (tests only; in this history as 53c4684, a cherry-pick with the same patch) | rteb-mutk-92a | PASS: 33/33 killed |
| MCP nested-span tests | 5747145 (tests only; in this history as f6e752b, a cherry-pick with the same patch) | rteb-mcp-1 | PASS: 340 passed, 1 xfailed |
| Harness tests (lid host) | 5747145 (f6e752b here) | rteb-plant-1 | PASS: 63 passed. The planted attribution defect fails the reconcile |

The 1 xfail is the documented limit in which two rotations inside one POST lose the middle file (`tests/test_gaps_load.py`).

Commits after 0597bbf touch only tests/, verification/ and README.md: `git diff --quiet 0597bbf 578a981 -- src/ pyproject.toml collector/` exits 0.

11/8: `git diff --quiet 0597bbf 9498ac8 -- src/ pyproject.toml collector/` exits 0 (checked before the push; the pre-share gate checks it again against the record).
