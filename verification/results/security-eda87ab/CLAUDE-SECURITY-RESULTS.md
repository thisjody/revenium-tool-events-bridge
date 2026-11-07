# Claude Security results

This scan covered `~/scratch/rteb-sec-eda87ab/src/bridge` (repository prefix `bridge/`) at revision `c3bd98d729d570687b2faae1f44f4f8b2e22785e` on branch `master`. It ran in codebase mode on 2026-11-07, starting at 18:34 UTC, at `medium` effort, and was limited to `src/`, `collector/otel-collector.yaml` and `fixtures/generate/make_collector_config.py`. **No findings survived verification.** Researchers proposed two candidates, and the three-lens panel rejected both. The repository's working tree held untracked files when the scan started.

## Coverage

The scope was limited to three paths at the owner's request, which covers 9 tracked files:

- the seven modules of `src/revenium_tool_events/`: `__init__.py`, `bridge.py`, `cli.py`, `events.py`, `otlp.py`, `sender.py` and `store.py`
- `collector/otel-collector.yaml`
- `fixtures/generate/make_collector_config.py`

A scoped scan is checked against its scope, not against the whole tree, so the whole-tree completeness check does not apply. The run was sized from those 9 files: about 1 component was asked for (roughly 25 files each), with up to 24 allowed. The inventory produced one component, `bridge-core`, which covers all three scoped paths.

Four researchers were dispatched and all four returned:

- `bridge-core`, for injection and input handling
- `bridge-core`, for authentication and authorization
- `bridge-core`, for cryptography and secrets
- the files outside the components, for every kind of vulnerability

The researchers report reading all 9 scoped files and list nothing as not reached.

The workflow dropped the memory-safety research lens for `bridge-core` (`bridge-core:memory-and-unsafe`). None of that group's researchers was asked about memory-safety bugs. The workflow made this decision from the inventory's language alone, because it took the code to be entirely in managed languages.

The inventory deliberately skipped these areas:

- `tests`: "Test code, not shipped product"
- `fixtures/strands`, `fixtures/adk`, `fixtures/generate/adk_fixture.py`, `fixtures/generate/_otel.py`, `fixtures/generate/strands_fixture.py` and `fixtures/generate/generate.sh`: "Test fixture data and generators, outside the requested scope"
- `schema`: "Static OpenAPI schema, outside the requested scope"

The panel finished in one verification run. No candidate was lost or left unverified.

## Findings

None. The panel rejected both candidates:

- **F1** (candidate C1): the loopback OTLP receivers have no authentication, so any local process could create billable Revenium events under the operator's API key, attributed to any organization or product. The vote was 1 of 3 to keep it, so the panel refuted it. The REACHABILITY and DEFENSES voters held that the receivers bind only to `127.0.0.1` (`collector/otel-collector.yaml:43` and `:45`). The only possible sender is therefore a process already running on the collector host, which has the same trust the design gives the instrumented apps. The IMPACT voter would have kept it at LOW.
- **F2** (candidate C2): when the base URL is plain-http loopback and an HTTP proxy is set, the API key could be sent in cleartext to an off-host proxy (`sender.py:169-171`, `:179`). All 3 voters rejected it. The operator's own environment sets both inputs (`REVENIUM_METERING_BASE_URL` and `HTTP_PROXY`), and the shipped default closes the path, so no attacker controls anything on it.

## What was verified

The pipeline ran the inventory and threat model, then the four researchers above, then a three-voter panel on each candidate (reachability, impact and defenses lenses), keeping a finding only on a 2-of-3 vote. That was 6 panel votes across 2 candidates, and neither candidate reached 2 votes. Every conclusion comes from reading the code. Nothing in the repository was executed: no tests were run and no exploit was attempted. The verification status is whatever `render_report.py` stamps from the vote record.
