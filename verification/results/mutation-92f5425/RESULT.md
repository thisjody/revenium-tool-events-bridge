# Mutation triage of rteb-mut-92f5425, and the kill check on 6e270c9

## Input run: rteb-mut-92f5425
On specter-lid in Discobox: 3 shards, mutmut 3.8.1, sha 92f5425. Verdict PASS.

| mutants | killed | survived | timeout | no tests |
|---|---|---|---|---|
| 2,474 | 1,921 | 546 | 6 | 1 |

## Survivors on lines changed 41627b4..92f5425
154 survivors and 6 timeouts. TRIAGE.md classifies each one.

| class | count |
|---|---|
| equivalent | 19 |
| boundary-only | 2 |
| real gap, could change billing (tested) | 15 |
| real gap, wrong value or API-only (tested) | 18 |
| real gap, text only (untested) | 100 |
| timeout (detected) | 6 |

The unchanged-line survivors (392, plus 1 with no tests) are read by module in TRIAGE.md. No tests were added for them.

## Kill check: rteb-mutk-92a
On specter-lid in Discobox: 1 shard, 2 workers, sha 6e270c9 (92f5425 plus tests/test_mutation_92f5425.py). Verdict PASS.
- The unmutated suite runs first: `351 passed, 1 xfailed`, pytest exit 0.
- Then the 33 target mutants, and only those (`all 2474 mine 33`), run in 73 s. The job fails if any target survives.

Result: **33 of 33 killed.** `diffs.txt` is empty.

```
otlp   _status_code 22 23 25 27 28 29 30 31 32 33 34 35 37   killed
otlp   _attrs 25, _clean 7, iter_spans 118 119 120         killed
bridge __init__ 11 12, _release_pending 24, _expire_waits 2 4 5   killed
cli    _tail 46 52 53, main 23 26 30 35 38 42                killed
```

```json
{"sha": "6e270c922912a10ce4aad7062a03ba582742427a", "verdict": "PASS", "fails": [], "shards": [{"shard": 0, "rc": "0", "timeout": false}]}
```

Runtime unchanged: `git diff --quiet 92f5425 HEAD -- src/ pyproject.toml collector/ README.md` exits 0.
