# Claude Security results

Codebase scan of `bridge/` (revenium-tool-events-bridge) at revision `85cc374850d37882bfd19710e8dab4693ba72df7` on branch `master`. The scope was limited to `src/`, `pyproject.toml`, `collector/`, `fixtures/generate/make_collector_config.py` and `verification/harness/` (24 tracked files). The scan started 2026-11-08 07:30 UTC at `medium` effort. **No findings survived verification.** Researchers proposed one candidate, and the three-voter panel rejected it 2–1. When the scan ran, the repository's working tree held uncommitted changes or untracked files.

## Coverage

The scan was limited to the bridge runtime (`src/revenium_tool_events/`, `pyproject.toml`, the shipped collector recipe in `collector/`), the fixture collector-config generator, and the verification harness (`verification/harness/`), as requested. The run was sized from the scope's 24 tracked files. At roughly 25 files per component, that called for 1 component (cap 24), and the inventory returned a single component, `bridge-core`, covering all of the scoped paths. The scope was not small enough for the single-researcher fast path, so the full medium pipeline ran: inventory, threat model, one researcher per vulnerability category, a breadth sweep, and the three-lens panel. Because the scan was scoped, the whole-tree completeness check does not apply (`not-applicable`).

Four researchers were dispatched and all four returned:
- `bridge-core`, for injection and input handling
- `bridge-core`, for authentication and authorization
- `bridge-core`, for cryptography and secrets
- one breadth sweep over the files outside the components, for every kind of vulnerability

The workflow pruned the memory-safety lens for `bridge-core` (`bridge-core:memory-and-unsafe`). None of that group's researchers was asked about memory-safety bugs. The workflow made that decision from the inventory's language alone, before the researchers were briefed, because it took the code to be entirely in managed languages.

The researchers reported reading every runtime module (`bridge.py`, `otlp.py`, `events.py`, `store.py`, `sender.py`, `cli.py`, `__init__.py`), `collector/otel-collector.yaml`, `pyproject.toml`, `make_collector_config.py`, and the harness's `prepare.sh`, `render.py`, `pytest.ini` and `tools/` (`supervisor.py`, `load_supervisor.py`, `load_analyze.py`, `soak_bridge.py`, `collector.tmpl.yaml`). By the researchers' own account, they did not fully read these:
- `verification/harness/tools/generator.py`, a load generator that posts spans to the local collector. They only grepped it for dangerous primitives and read its `main()`.
- `verification/harness/tests/`, the harness's unit tests and fakes, which they treated as background.

The inventory deliberately left these areas out, all of them outside the requested scope:
- `tests/`: "Test suite outside the scoped directories; not product code"
- `fixtures/strands`, `fixtures/adk`, and the other fixture generators (`adk_fixture.py`, `_otel.py`, `strands_fixture.py`, `generate.sh`): "Recorded fixture data and generators outside the scoped files"
- `schema/`: "Static OpenAPI schema, outside scope"
- `verification/results/`: "Generated reports and logs from prior runs, not code"

The panel finished in one verification run. No candidate was lost, handed on, or left unverified.

## Findings

No findings survived verification.

The one candidate (reported as F1) was rejected by a complete panel, 2 votes to 1. The researcher rated it LOW: "Shipped collector recipe accepts unauthenticated OTLP spans, and the bridge bills every span it receives under the operator's metering key" (`collector/otel-collector.yaml:35`, CWE-306). The two rejecting votes:
- **Reachability:** both receivers bind to 127.0.0.1, so only a process on the same host can post spans. A process running as the agent's or the bridge's user could already read the metering key. The documented trust boundary is the host (README line 121).
- **Defenses:** an unauthenticated loopback OTLP receiver is the standard design for telemetry ingestion. Only a hostile local user under a different account gains anything, and that gain is limited to adding entries to the operator's own metering account.

The impact voter confirmed it at LOW. In that voter's view, a different local user could still write priced tool events under any organization or product and use up the key's rate budget, and a documented assumption is not a mitigation. If shared multi-user collector hosts are part of your deployment, consider adding an authenticator to the OTLP receivers.

## What was verified

All four researchers returned. Their single candidate went to a three-voter panel (reachability, impact, defenses) that needs 2 of 3 votes to keep a finding. The panel rejected it 1–2, so the report holds no findings. The verification status is the one `render_report.py` stamps from the vote record. Every conclusion here comes from reading the code: no code from the repository was executed, no tests were run, and no exploit was attempted.
