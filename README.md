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

- **Selects tool runs by a positive allow-list.** A span is a tool run only if `gen_ai.operation.name` is exactly `execute_tool` and it names a tool with an identifier. Other operations are never emitted, whether known or not: `chat`, `generate_content`, `embeddings`, `invoke_agent`, `create_agent`, `invoke_workflow`, `execute_event_loop_cycle`, or anything new. The span name alone doesn't count. ADK's `(merged tools)` placeholder span is not a tool run, since each parallel call also has its own span and counting the wrapper would double-bill.
- **Attributes each tool run to its agent.** The agent is the nearest `invoke_agent` ancestor. A nested agent run inside a tool, such as an ADK `AgentTool` or a Strands agent-as-tool, gets its own agent. Agent spans are read for their name only and are never emitted. Agent spans end after the tools they run, so they usually arrive in a later export. The bridge holds a tool span until its agent span arrives, or until `--max-wait-seconds` (default 900), and then sends it without an agent.
- **Sends one event per tool run.** `transactionId` is `uuid5(namespace, "<trace_id>:<span_id>")`. The body is canonical JSON built only from the span, its ancestors and its resource. Every send carries `Idempotency-Key: <transactionId>`. The bridge keeps a sent flag per event in SQLite. If that state is lost and the input is replayed within Revenium's 24-hour window, Revenium replays its first answer for the same key and body ([Idempotency](https://docs.revenium.io/integrations/idempotency)). A replay that resolves differently gets `409 idempotency_key_mismatch`, for example a tool sent unattributed after a timeout and replayed later with its agent. The bridge counts that as delivered, because Revenium already holds an event for that tool run.
- **Crash-safe.** Each input line, its pending tool spans, its finished events and the new file offset are committed in one SQLite transaction. A crash replays at most one line. Events not yet marked sent are re-sent under the same key.
- **One bad event never stops metering.** See [Delivery](#delivery-and-the-dead-letter-table).
- **Fails open.** Lines that aren't JSON, malformed exports, out-of-range span times and lines over 64 MB are skipped and logged, and the bridge moves on. The bridge runs beside the process that produced the spans and never raises into it.
- **Follows rotation.** The input is read through an open handle, like `tail -F`. When the collector rotates the file, the bridge reads the old file to its end before switching to the new one. If the file is replaced while the bridge is stopped, the new file is read from the start, and lines written to the old file after the bridge's last read are missed.

### What an event carries

| Field | From |
|---|---|
| `transactionId` | `uuid5` of trace id + span id |
| `toolId` | `gen_ai.tool.name` |
| `operation` | `"execute"` (the SDK's default) |
| `durationMs`, `timestamp` | span start/end |
| `success` | span status is not ERROR and the span has no `error.type` |
| `errorMessage` | on failure only: the exception **class**, `error.type` or, on a failed span, `exception.type` from its exception event; otherwise `"error"` |
| `agent` | span's own `revenium.agent.name`/`gen_ai.agent.name`, else nearest `invoke_agent` ancestor's, else resource `revenium.agent.name` |
| `agenticJobId`, `organizationName`, `productName` | `revenium.job.id`, `revenium.organization.name`, `revenium.product.name`: the first found on the span or its ancestors, up to and including the nearest `invoke_agent` span; otherwise the resource |
| `traceId` | the OTel trace id, to line up with completions in Trace Analytics |
| `usageMetadata` | `spanId`, plus `toolType`, `toolCallId`, `agentId` and `instrumentationScope` when present |

### What it never sends

- **Content.** No prompts, completions, tool arguments, tool results or system instructions. The span parser reads a fixed list of attributes and keeps a value only if it looks like an identifier (agent, organization and product names may also contain spaces). Free text is dropped when it is read, so it never reaches the state file either.
- **Secrets.** Not the `revenium.api_key` resource attribute, and no exception messages, stack traces or span status messages. Following `revenium-python-sdk`, a failure sends its class only. Free text placed in an identifier field (for example `error.type: "ValueError: password=..."`) is dropped. A secret that is itself shaped like an identifier would pass, so keep tool, agent, organization and product names non-sensitive.
- **Tokens or `costUsd`.** Model calls under a tool are already metered as completions, and the tool's price comes from Revenium's Tool Registry.
- **`subscriberCredential`.**

## Delivery and the dead-letter table

Each event in the outbox is sent on its own schedule. Tool events don't depend on each other: each carries its own `transactionId`, timestamp, agent and trace, so the order they reach Revenium doesn't change what Revenium records. A failing event steps aside and the ones behind it go out.

| Revenium answers | The event | Sending |
|---|---|---|
| 2xx, or `409 idempotency_key_mismatch` | marked sent | continues |
| 400, 413, 422, other 409s and other 4xx | moved to the **dead-letter table** with its HTTP status, error code and reason `rejected`, logged by event key | continues |
| 5xx, 408, 425, `409 idempotency_key_in_progress`, a timeout or network error | retried later under the same `Idempotency-Key` and body, with its own backoff (1 s, 2 s, 4 s ... up to 5 minutes) | continues |
| 429 | retried later, as above | pauses this pass; the bridge backs off |
| a 3xx, 401, 403 or 404 (wrong address or key, for every event) | kept | pauses; the bridge backs off up to 5 minutes |

Five transient failures in a row read as an outage, not a bad event, and pause the pass too, so the bridge doesn't hammer an endpoint that's down. A single failing event never slows the rest.

An event also goes to the dead-letter table when:
- it is still failing transiently 24 hours after it was queued (reason `retry_window_expired`). Revenium deduplicates a resend under the same key for 24 hours, so retrying past that could store a second event if an earlier attempt landed unseen;
- the outbox holds more than 100,000 unsent events (reason `outbox_full`, oldest first).

Dead-letter rows keep the event body, which carries no content (see below), so they can be sent again. Logs and the CLI show only the event key, status, code, reason and attempt count. The table is capped at 100,000 rows, oldest forgotten first, with a log line.

```bash
revenium-tool-events status --state state.db        # {"dead_letter": 1, "pending": 0, "ready": 2, "retrying": 1, "sent": 40}
revenium-tool-events dead-letter --state state.db   # one JSON line per dead-lettered event
revenium-tool-events dead-letter --state state.db --requeue <transactionId> ...   # or --requeue-all
```

A requeued event goes back in the outbox under the same key and body, and the running bridge sends it. Requeue refuses an event that may already be stored (a timeout, 408, 429 or 5xx, or reason `retry_window_expired`) once it is more than 24 hours old, because Revenium no longer deduplicates its key and a resend could bill it twice; `--force` overrides that. A state file from 0.1.0 has its rejected and dropped events moved into the dead-letter table when it is opened.

## What it does not do

- It has not been run against a live Revenium account. Whether Revenium accepts the events is untested.
- It doesn't register tools. Register each `toolId` in Revenium's Tool Registry to price it.
- It doesn't create agentic jobs or report outcomes.
- It reads OTLP/JSON lines from a file. It is not an OTLP receiver or a collector component.
- `once` mode sends every pending tool span when it finishes, so a tool whose agent span hasn't been written yet goes unattributed. Use `tail` for live input.
- It trusts its input. Any local process that can post to the collector's loopback receiver can create tool events.

## Use

```bash
pip install .            # stdlib only at runtime; Python 3.10+
export REVENIUM_METERING_API_KEY=rev_mk_...         # same variable Revenium's SDKs read
# export REVENIUM_METERING_BASE_URL=https://...     # optional, as in the SDKs
revenium-tool-events tail --input /var/lib/otel/genai-traces.jsonl --state /var/lib/revenium-tool-events/state.db
revenium-tool-events once --input traces.jsonl --state /tmp/s.db --dry-run   # print events, send nothing
revenium-tool-events status --state /var/lib/revenium-tool-events/state.db       # counts, including dead letters
```

### Collector recipe

[`collector/otel-collector.yaml`](collector/otel-collector.yaml) is for otelcol-contrib (tested with v0.139.0). On every span it:
- keeps an **allow-list** of attributes and drops the rest: the GenAI identifiers, model, provider, token usage and finish reasons Revenium reads, `revenium.*` attribution, and `error.type`. This removes content from any framework, including ones the recipe doesn't name, and deletes `revenium.api_key`;
- drops span events other than `exception`, and keeps only `exception.type` on those;
- blanks span status messages;
- maps `gen_ai.agent.name` to `revenium.agent.name`.

The strip runs with `error_mode: propagate`, so a failure drops the batch instead of passing it through unstripped. Span names are not rewritten, so keep content out of them. The recipe sends every stripped span to Revenium's OTLP endpoint, which meters the model spans and skips the rest by design. It also writes the same spans to the file the bridge reads. The bridge doesn't rely on the recipe: run against raw, unstripped spans, it produces the same events.

Sending: the base URL must be `https` (plain `http` only to a loopback host), may not contain credentials, and redirects are never followed, so the API key only goes where you point it.

## Tests

The tests run on real spans. `fixtures/adk` and `fixtures/strands` hold JSONL captured through the recipe collector from Google ADK 2.13.0 and Strands Agents 1.63.0, driven by stub models, so no API key is needed. `fixtures/generate/` regenerates them. Each fixture has `raw.jsonl` (what the app emitted, planted secrets included) and `recipe.jsonl` (after the recipe). The runs include:
- parallel tool calls in one model turn;
- sub-agent fan-out (ADK `ParallelAgent`, ADK `AgentTool`, a Strands agent called from a tool);
- a failing tool.

They were exported in tiny batches, so tool spans arrive before the agent spans that own them.

```bash
uv run --extra test pytest -q                                            # the suite
uv run --extra test --with revenium-python-sdk --with respx pytest -q    # plus parity with Revenium's own SDK
```

What the tests check:
- every event is valid against the published schema, closed to unknown fields;
- every event uses only fields the SDK itself sends (its real POST, caught with respx), with the same JSON types;
- planted API keys, tool arguments, exception messages and status messages never reach the wire, the logs or the state file;
- one event per tool run, through a retried export, a full replay, a lost state file (deduplicated by a fake Revenium with the documented idempotency rules), a 503 retry, a crash mid-line and a crash between the POST and the sent mark;
- a poison event (5xx forever, a timeout, or a 4xx) doesn't stop the events behind it; a rejected event is dead-lettered with its status and logged by key only; a transient failure backs off and is stored exactly once; an outage or a 429 pauses sending; dead letters show in the CLI and can be requeued;
- a new line only re-checks the pending tool spans of its own traces;
- the right agent for each tool, including when the agent span arrives exports later and when agents nest;
- rejection of unknown operations and agent spans;
- no tokens or cost on a tool whose child is an LLM call;
- the exception class only on failure.

## License

MIT
