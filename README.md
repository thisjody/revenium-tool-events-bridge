# revenium-tool-events-bridge

Meter agent tool runs in Revenium from the OpenTelemetry spans your agent framework already emits.

Revenium's OTLP endpoint meters model calls. It skips `execute_tool`, `invoke_agent` and `create_agent` spans on purpose, because they are not LLM calls ([OTLP Integration](https://docs.revenium.io/integrations/otlp-integration)). That leaves tool runs unmetered for anyone whose only instrumentation is OTel. This bridge fills that gap. It reads `execute_tool` spans and posts one event per tool run to Revenium's tool events API (`POST /meter/v2/tool/events`), attributed to the agent that ran the tool.

**Status:** schema-valid; server-side acceptance untested. Every event validates against Revenium's published `ToolEventMetadataResource` schema, closed to unknown fields, and against the payload Revenium's own Python SDK sends. No event has been sent to a live Revenium account.

## Lineage

Built fresh, in the shape of [`revenium/ark-revenium-bridge`](https://github.com/revenium/ark-revenium-bridge). Like that bridge, it reads the OTel Collector's `file` exporter output and posts to Revenium. Ark's bridge meters LLM spans; this one meters the tool spans beside them.

It is built to the contract in [`revenium/revenium-mlflow-sdk`](https://github.com/revenium/revenium-mlflow-sdk):
- `metering/tools.py` asks for exactly one event per logical tool execution, keyed by default on `(trace_id, span_id)`;
- `tracing/eligibility.py` keeps `execute_tool` and `invoke_agent` out of the completion path, to avoid double counting.

It is offered as input to that SDK's Phase 5 (tool metering), for frameworks that emit OTel GenAI spans directly rather than through MLflow.

## What it does

```
agent framework --OTLP--> OTel Collector --+--> Revenium OTLP (model spans, metered there)
 (ADK, Strands, ...)     (recipe below)    |
                                           +--> file --> revenium-tool-events --> POST /meter/v2/tool/events
```

- **Selects tool runs by a positive allow-list.** A span is a tool run only if `gen_ai.operation.name` is exactly `execute_tool`. Other operations are never emitted, whether known or not: `chat`, `generate_content`, `embeddings`, `invoke_agent`, `create_agent`, `invoke_workflow`, `execute_event_loop_cycle`, or anything new. The span name alone doesn't count. ADK's `(merged tools)` placeholder span is skipped, since each parallel call also has its own span and counting the wrapper would double-bill.
- **Attributes each tool run to its agent.** The agent is the nearest `invoke_agent` ancestor. A nested agent run inside a tool, such as an ADK `AgentTool` or a Strands agent-as-tool, gets its own agent. Agent spans are read for their name only and are never emitted. Agent spans end after the tools they run, so they usually arrive in a later export. The bridge holds a tool span until its agent span arrives, or until `--max-wait-seconds` (default 900), and then sends it without an agent.
- **Sends one event per tool run.** `transactionId` is `uuid5(namespace, "<trace_id>:<span_id>")`, and the body is canonical JSON built only from the span. Every send carries `Idempotency-Key: <transactionId>`. The bridge keeps a sent flag per event in SQLite. If that state is lost, Revenium's idempotency replays the first answer for the same key and body ([Idempotency](https://docs.revenium.io/integrations/idempotency)), within its 24-hour window.
- **Crash-safe.** Each input line, its pending tool spans, its finished events and the new file offset are committed in one SQLite transaction. A crash replays at most one line. Events not yet marked sent are re-sent under the same key.
- **Fails open.** A bad line is skipped. When Revenium is unreachable, events wait in the outbox (bounded, oldest dropped first, logged). A 401/403 holds the outbox. Nothing raises into the process that produced the spans, because the bridge runs beside it.

### What an event carries

| Field | From |
|---|---|
| `transactionId` | `uuid5` of trace id + span id |
| `toolId` | `gen_ai.tool.name` |
| `operation` | `"execute"` (the SDK's default) |
| `durationMs`, `timestamp` | span start/end |
| `success` | span status is not ERROR and no `error.type` |
| `errorMessage` | on failure only: the exception **class** (`error.type`, or `exception.type` from the span's exception event), else `"error"` |
| `agent` | span's own `revenium.agent.name`/`gen_ai.agent.name`, else nearest `invoke_agent` ancestor's, else resource `revenium.agent.name` |
| `agenticJobId`, `organizationName`, `productName` | `revenium.job.id`, `revenium.organization.name`, `revenium.product.name` on the span, an ancestor below the agent, or the resource |
| `traceId` | the OTel trace id, to line up with completions in Trace Analytics |
| `usageMetadata` | `spanId`, plus `toolType`, `toolCallId`, `agentId` and `instrumentationScope` when present |

### What it never sends

- **Content.** No prompts, completions, tool arguments, tool results or system instructions. The span parser reads a fixed list of identifier attributes and nothing else.
- **Secrets.** Not the `revenium.api_key` resource attribute, and no exception messages, stack traces or span status messages. Following `revenium-python-sdk`, a failure sends its class only. Identifier fields must look like identifiers, so free text placed in one (for example `error.type: "ValueError: password=..."`) is dropped.
- **Tokens or `costUsd`.** Model calls under a tool are already metered as completions, and the tool's price comes from Revenium's Tool Registry.
- **`subscriberCredential`.**

## What it does not do

- It has not been run against a live Revenium account. Whether Revenium accepts the events is untested.
- It doesn't register tools. Register each `toolId` in Revenium's Tool Registry to price it.
- It doesn't create agentic jobs or report outcomes.
- It reads OTLP/JSON lines from a file. It is not an OTLP receiver or a collector component.
- On log rotation it starts the new file from 0. Lines written to the old file after the bridge's last read are missed. Size rotation to suit your volume.

## Use

```bash
pip install .            # stdlib only at runtime; Python 3.10+
export REVENIUM_METERING_API_KEY=rev_mk_...         # same variable Revenium's SDKs read
# export REVENIUM_METERING_BASE_URL=https://...     # optional, as in the SDKs
revenium-tool-events tail --input /var/lib/otel/genai-traces.jsonl --state /var/lib/revenium-tool-events/state.db
revenium-tool-events once --input traces.jsonl --state /tmp/s.db --dry-run   # print events, send nothing
```

### Collector recipe

[`collector/otel-collector.yaml`](collector/otel-collector.yaml) is for otelcol-contrib (tested with v0.139.0). On every span it:
- strips content attributes (OTel GenAI, ADK's `gcp.vertex.agent.*`, OpenInference input/output);
- drops span events other than `exception`, and strips each exception event to its `exception.type`;
- blanks span status messages and deletes a `revenium.api_key` resource attribute;
- maps `gen_ai.agent.name` to `revenium.agent.name`.

It then sends model spans to Revenium's OTLP endpoint and writes the same stripped spans to the file the bridge reads. The bridge doesn't rely on the recipe: run against raw, unstripped spans, it produces the same events.

## Tests

The tests run on real spans. `fixtures/adk` and `fixtures/strands` hold JSONL captured through the recipe collector from Google ADK 2.13.0 and Strands Agents 1.63.0, driven by stub models, so no API key is needed. `fixtures/generate/` regenerates them. Each fixture has `raw.jsonl` (what the app emitted, planted secrets included) and `recipe.jsonl` (after the recipe). The runs include:
- parallel tool calls in one model turn;
- sub-agent fan-out (ADK `ParallelAgent`, ADK `AgentTool`, a Strands agent called from a tool);
- a failing tool.

They were exported in tiny batches, so tool spans arrive before the agent spans that own them.

```bash
pip install -e '.[test]' revenium-python-sdk respx
pytest
```

What the tests check:
- every event is valid against the published schema, closed to unknown fields;
- every event uses only fields the SDK itself sends (its real POST, caught with respx), with the same JSON types;
- planted API keys, tool arguments, exception messages and status messages never reach the wire, the logs or the state file;
- one event per tool run, through a retried export, a full replay, a lost state file (deduplicated by a fake Revenium with the documented idempotency rules), a 503 retry, a crash mid-line and a crash between the POST and the sent mark;
- the right agent for each tool, including when the agent span arrives exports later and when agents nest;
- rejection of unknown operations and agent spans;
- no tokens or cost on a tool whose child is an LLM call;
- the exception class only on failure.

## License

MIT
