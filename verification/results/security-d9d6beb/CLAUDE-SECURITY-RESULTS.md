# Claude Security results

On 2026-11-07, starting at 18:50 UTC, Claude Security scanned the codebase at `bridge/` (commit `59cbe13`, branch `master`) at `medium` effort. The scan was scoped to `src/`, `collector/otel-collector.yaml` and `fixtures/generate/make_collector_config.py`, which is 9 tracked files. **No findings survived verification.** The researchers raised one candidate. The panel rejected it unanimously (see below). The repository's working tree held uncommitted changes or untracked files when the scan ran.

## Coverage

The requested scope is the bridge's product code: the `revenium_tool_events` package (`__init__.py`, `bridge.py`, `cli.py`, `events.py`, `otlp.py`, `sender.py`, `store.py`), the OpenTelemetry Collector config, and the script that generates that config. The run was sized from the scope's 9 tracked files. That called for about 1 component of roughly 25 files, with at most 24 kept. The inventory produced one component, `bridge-core`, which covers all three scoped paths. 4 researchers were dispatched and all 4 returned. They covered:

- bridge-core, for injection and input handling
- bridge-core, for authentication and authorization
- bridge-core, for cryptography and secrets
- one breadth sweep over the files outside the components, for every kind of vulnerability

The researchers report reading all 9 scoped files to a conclusion. Their declared not-reached paths are the other `fixtures/generate/` scripts (`generate.sh`, `adk_fixture.py`, `strands_fixture.py`, `_otel.py`), all outside the scope. `generate.sh` was consulted only to confirm that the paths it passes to `make_collector_config.py` are fixed repository paths.

The run deliberately did not examine `tests`, `schema`, `fixtures/strands`, `fixtures/adk` or the other fixture generators listed above. The inventory's reason: "Tests, schema, recorded fixtures and fixture generators are outside the stated scan scope and not shipped product code".

The component `bridge-core:memory-and-unsafe` was pruned. None of bridge-core's researchers was asked about memory-safety bugs. The workflow decided this from the inventory's language alone, before the researchers were briefed, because it took the code to be entirely in managed languages.

The completeness check is not applicable, because this was a scoped scan. The panel needed 1 verification run. No candidate was lost or left unverified.

## Findings

No findings survived verification.

Rejected candidate (C1, raised as LOW): "Unauthenticated OTLP receivers let any local process inject billable tool events with arbitrary organization/product/agent attribution" (`collector/otel-collector.yaml:42-45`). All three panel lenses voted false positive. Both OTLP receivers bind only to `127.0.0.1`, so a sender must already be running code on the application host. The design deliberately trusts the instrumented producer to set the `revenium.*` attribution fields (`bridge.py:147-181`), and README.md:122 documents that trust decision.

## What was verified

The scan inventoried the scope and built a threat model. Four researchers then read the scope, three by vulnerability category and one breadth sweep. The single candidate went to a three-lens panel (reachability, impact, defenses) and was rejected 0/3. Every conclusion comes from reading the code. No tests, exploits or repository code were executed. The verification status is the one `render_report.py` stamps from the vote record.
