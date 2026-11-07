# revenium-tool-events-bridge

Meter agent tool runs in Revenium from the OpenTelemetry spans your agent framework already emits.

Revenium's OTLP endpoint meters model calls. It skips `execute_tool`, `invoke_agent` and `create_agent` spans on purpose, because they are not LLM calls ([OTLP Integration](https://docs.revenium.io/integrations/otlp-integration)). That leaves tool runs unmetered for anyone whose only instrumentation is OTel. This bridge fills that gap. It reads `execute_tool` spans and posts one event per tool run to Revenium's tool events API (`POST /meter/v2/tool/events`), attributed to the agent that ran the tool.

**Status:** accepted by Revenium's live API (2026-11-04). Every event from the ADK and Strands fixtures was accepted, a replay with lost state was deduplicated, and the read-back matches on tool, success and count. See [Verified live](#verified-live) for exactly what was and wasn't confirmed. Every event also validates against Revenium's published `ToolEventMetadataResource` schema, closed to unknown fields, and against the payload Revenium's own Python SDK sends.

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

- **Selects tool runs by a positive allow-list.** A span is a tool run only if `gen_ai.operation.name` is exactly `execute_tool` and it names a tool with an identifier. Other operations are never emitted, whether known or not: `chat`, `generate_content`, `embeddings`, `invoke_agent`, `create_agent`, `invoke_workflow`, `execute_event_loop_cycle`, or anything new. The span name alone doesn't count. A tool name that isn't an identifier, such as `Read website content`, is not sent and is logged; it is never cut down to its first word, which would bill different tools under one name. ADK's `(merged tools)` placeholder span is not a tool run, since each parallel call also has its own span and counting the wrapper would double-bill.
- **Attributes each tool run to its agent.** The agent is the nearest `invoke_agent` ancestor. A nested agent run inside a tool, such as an ADK `AgentTool` or a Strands agent-as-tool, gets its own agent. Agent spans are read for their name only and are never emitted. Agent spans end after the tools they run, so they usually arrive in a later export. The bridge holds a tool span until its agent span arrives, or until `--max-wait-seconds` (default 900), and then sends it without an agent. A tool span that names its own agent waits the same way, for the job, organization and product its ancestors carry, and keeps its own agent name. The walk up the parent chain stops after 64 ancestors, so a tool nested deeper than that under its agent is sent without one.
- **Sends one event per tool run.** `transactionId` is `uuid5(namespace, "<trace_id>:<span_id>")`. The body is canonical JSON built only from the span, its ancestors and its resource. Every send carries `Idempotency-Key: <transactionId>`. The bridge keeps a sent flag per event in SQLite. If that state is lost and the input is replayed within Revenium's 24-hour window, Revenium replays its first answer for the same key and body ([Idempotency](https://docs.revenium.io/integrations/idempotency)). A replay that resolves differently gets `409 idempotency_key_mismatch`, for example a tool sent unattributed after a timeout and replayed later with its agent. The bridge counts that as delivered, because Revenium already holds an event for that tool run. A span exported again later, by a retried export or a replayed batch, maps to the same key. The bridge keeps the key of every sent or dead-lettered event for 30 days from when it was queued, so a duplicate that arrives past Revenium's 24 hours is not sent again.
- **Crash-safe.** Each input line, its pending tool spans, its finished events and the new file offset are committed in one SQLite transaction. A crash replays at most one line. Events not yet marked sent are re-sent under the same key. Each attempt is recorded before its POST, so an event whose POST landed just before the process died is still under the [retry window](#delivery-and-the-dead-letter-table) when the bridge restarts, and still counts as attempted if it is dead-lettered later. The state file is created owner-only (`0600`), and is never opened through a symlink.
- **One bad event never stops metering.** See [Delivery](#delivery-and-the-dead-letter-table).
- **Fails open.** Lines that aren't JSON, malformed exports and lines over 16 MiB (newline included) are skipped and logged, each on its own, and the bridge moves on. A tool span whose start or end time is missing, out of range or reversed is dropped and logged, never sent with a made-up date or duration. The bridge runs beside the process that produced the spans and never raises into it.
- **Follows rotation.** The input is read through an open handle, like `tail -F`. When the collector rotates the file, the bridge reads the old file to its end before switching to the new one. A long backlog doesn't hold that up: a sending pass hands back every 5 seconds (`flush_seconds`), so the input is read again between slices. Two rotations between two reads of the input would skip the middle file: inside one POST (bounded by its timeouts), or while one long read of a very large file is in progress; the shipped recipe rotates at 100 MB, tens of thousands of events apart. If the file is replaced while the bridge is stopped, the new file is read from the start, and lines written to the old file after the bridge's last read are missed. A file truncated in place (as `copytruncate` does) is read from the start too, even if the collector has already written past the old offset again by the time the bridge looks: the bridge keeps a SHA-256 of the last bytes it read (the last line, up to 64 KiB) and checks the file still matches it. The input must be a regular file; a FIFO, device or socket is refused.
- **Stops cleanly and keeps one connection.** In `tail`, SIGTERM or SIGINT is honoured between POSTs, even with a backlog; what's still due goes out on the next start. In `once`, SIGTERM is honoured the same way and Ctrl-C interrupts at once (the state is crash-safe). `once` exits 1 when it finishes with any event still unsent (a signal, Revenium unavailable or refusing, or events waiting to retry), and prints how many as `unsent`; run it again within 23 hours of an event's first attempt and it goes out under the same key (an event not yet attempted has no such limit). `--dry-run` works with `once` only. POSTs reuse one kept-alive connection, and a connect gives up on an address after 3 seconds and tries the next one, so one bad address behind `api.revenium.ai` costs seconds, not a 10-second wait per POST. With `HTTPS_PROXY`/`HTTP_PROXY` set, each POST goes through the proxy on its own connection.
- **Bounded.** The bridge keeps up to 1,000,000 span skeletons for attribution, for up to 24 hours. Beyond that the oldest are forgotten, with a log line, and a tool span whose agent span was forgotten is sent without an agent after its wait. The keys of events that have left the outbox are kept for 30 days, to drop late duplicates.

### What an event carries

| Field | From |
|---|---|
| `transactionId` | `uuid5` of trace id + span id. Revenium parses it as a UUID; an OTel span id isn't one. Also the `Idempotency-Key` |
| `toolId` | `gen_ai.tool.name` (see [Keep `toolId` low-cardinality](#keep-toolid-low-cardinality)) |
| `operation` | `"execute"` (the SDK's default) |
| `durationMs` | span end minus start |
| `timestamp` | span end, in milliseconds: when the call finished, as Revenium's Python, Node and Go SDKs stamp it |
| `success` | always sent, `true` or `false`: span status is not ERROR and the span has no `error.type` |
| `errorMessage` | on failure only: the exception **class**, `error.type` or, on a failed span, `exception.type` from its exception event; otherwise `"error"` |
| `agent` | span's own `revenium.agent.name`/`gen_ai.agent.name`, else nearest `invoke_agent` ancestor's, else resource `revenium.agent.name` |
| `agenticJobId`, `organizationName`, `productName` | `revenium.job.id`, `revenium.organization.name`, `revenium.product.name`: the first found on the span or its ancestors, up to and including the nearest `invoke_agent` span; otherwise the resource. `agenticJobId` is sent only when the whole value matches Revenium's pattern (the rule `revenium-python-sdk` applies); otherwise it's left out and the event still goes |
| `traceId` | the OTel trace id, to line up with completions in Trace Analytics |
| `usageMetadata` | `spanId`, plus `toolType`, `toolCallId`, `agentId` and `instrumentationScope` when present |

### Keep `toolId` low-cardinality

Revenium registers every `toolId` it hasn't seen as a new tool priced at $0 (BACK-5127 in `revenium-mcp`). Strict ingestion doesn't cover tools. So a `toolId` that carries a per-call value, such as an argument, a URL, a call id or a timestamp, adds a registry row per call, and every one of those calls is metered at $0.

`toolId` is `gen_ai.tool.name` and nothing else: never arguments, never `gen_ai.tool.call.id` (that goes in `usageMetadata.toolCallId`). Name tools the way you'd register them, one name per priced tool, and register each name in the Tool Registry before it's sent. As a guard, a tool event whose `toolId` contains a URL, a UUID, a hex id of 16 or more characters or a number of 8 or more digits is not sent. It goes to the dead-letter table with reason `dynamic_tool_id`. If that name really is stable, requeue it and it is sent as it is.

### Agentic jobs must exist first

hermes-revenium learned that Revenium creates a job for any `agenticJobId` it hasn't seen, with an empty name and type that the job's real create later can't set (it gets a 409). That was through completions. For tool events, the live run saw the opposite: a tool event naming an unseen job was accepted (201) and no job was created (`GET /v2/api/jobs/{id}` still answered 404 three minutes later). Either way, the event doesn't land on a job that doesn't exist. This bridge doesn't create jobs. Set `revenium.job.id` only on spans whose job your code has already created with Revenium's jobs API. Otherwise leave it unset and the tool events go without a job.

### What it never sends

- **Content.** No prompts, completions, tool arguments, tool results or system instructions. The span parser reads a fixed list of attributes and keeps a value only if it looks like an identifier. Agent, organization and product names may also contain spaces, up to four words, with no run of 8 or more digits, so a sentence or a card number is not taken for a name. Free text is dropped when it is read, so it never reaches the state file either.
- **Secrets.** Not the `revenium.api_key` resource attribute, and no exception messages, stack traces or span status messages. Following `revenium-python-sdk`, a failure sends its class only. Free text placed in an identifier field (for example `error.type: "ValueError: password=..."`) is dropped; a free-text `error.type` still marks the run failed. A secret that is itself shaped like an identifier would pass, so keep tool, agent, organization and product names non-sensitive.
- **Tokens or `costUsd`.** Model calls under a tool are already metered as completions, and the tool's price comes from Revenium's Tool Registry.
- **`subscriberCredential`.**

## Delivery and the dead-letter table

Each event in the outbox is sent on its own schedule. Tool events don't depend on each other: each carries its own `transactionId`, timestamp, agent and trace, so the order they reach Revenium doesn't change what Revenium records. A failing event steps aside and the ones behind it go out.

| Revenium answers | The event | Sending |
|---|---|---|
| 2xx, or `409 idempotency_key_mismatch` | marked sent | continues |
| 400, 413, 422, other 409s and other 4xx | moved to the **dead-letter table** with its HTTP status, error code and reason `rejected`, logged by event key | continues; five in a row pause the pass |
| 5xx, 408, 425, `409 idempotency_key_in_progress`, a timeout or network error | retried later under the same `Idempotency-Key` and body, with its own backoff (1 s, 2 s, 4 s ... up to 5 minutes) | continues |
| 429 | retried later, as above | pauses this pass; the bridge backs off |
| a 3xx, 401, 403 or 404 (wrong address or key, for every event) | kept | pauses; the bridge backs off up to 5 minutes |

Five transient failures in a row read as an outage, not a bad event, and pause the pass too, so the bridge doesn't hammer an endpoint that's down. A single failing event never slows the rest.

**Staying inside Revenium's limits** ([Rate Limits](https://docs.revenium.io/integrations/rate-limits)):
- Sends are paced to 100 per second, Revenium's per-key ceiling on `/meter/v2/**`. If an SDK meters completions under the same key, lower `--max-rps` so the two together stay under 100.
- Five 4xx rejections in a row pause the pass. Revenium puts a key with sustained 4xx into a cooldown that doubles up to an hour, and that would also slow the key's completion metering.
- Every pause waits at least as long as Revenium's `Retry-After`, and a retried event waits at least that long too.
- Every event is checked locally before it is sent: the published schema's fields and types, the required `toolId` and `timestamp`, the `agenticJobId` pattern, an explicit `success`, and a UUID `transactionId` that equals the `Idempotency-Key`. Each is also checked against what the bridge itself builds: no `costUsd`, `subscriberCredential` or `workflowId`, identifiers where it writes identifiers, names where it writes names, and nothing in `usageMetadata` but its five ids. A row put in the outbox by anything else fails here. An event that fails is never sent. It goes to the dead-letter table with reason `invalid`, so a bad body can't put the key into that cooldown.

An event also goes to the dead-letter table when:
- it is still failing transiently 23 hours after its first POST that could have reached Revenium (reason `retry_window_expired`). The window starts there, not when the event was queued: an event that waited a day behind a refused key or a backlog still gets its full 23 hours of retries. Revenium deduplicates a resend under the same key for 24 hours from when it stores it, and nothing can be stored before that first POST, so retrying past that could store a second event if an earlier attempt landed unseen. The bridge stops an hour short because it measures the window on the host's clock: after a clock stepped back by NTP or a VM restore, or a slow last POST, a resend still lands inside Revenium's 24 hours. The window is checked when a pass starts and again just before each POST, so a long pass can't carry an event past it. This holds in `once` mode too, and for an attempt cut off by a crash. A `3xx`, `401`, `403` or `404` stores nothing, so it doesn't start the window and doesn't count as an attempt;
- the outbox holds more than `--max-outbox` unsent events (default 100,000; reason `outbox_full`, oldest first) after a pass in which Revenium wasn't taking events, or more than 10 times that at any time. A large backlog drains first while Revenium is healthy; `once` reports what it capped as `outbox_full` and exits 1;
- it fails the local check before sending (reason `invalid`) or its `toolId` looks per-call (reason `dynamic_tool_id`). Neither was ever sent.

Revenium's validation errors carry no `error.code`, so for a 400 the recorded code names the field it refused, `invalid.<field>` or `missing.<field>` (for example `invalid.agenticJobId`, `missing.timestamp`), never the server's message. Dead-letter rows keep the event body, which carries no content (see below), so they can be sent again. Logs and the CLI show only the event key, status, code, reason and attempt count. The table is capped at 100,000 rows, oldest forgotten first, with a log line.

```bash
revenium-tool-events status --state state.db        # {"dead_letter": 1, "pending": 0, "ready": 2, "retrying": 1, "sent": 40}
revenium-tool-events dead-letter --state state.db   # one JSON line per dead-lettered event
revenium-tool-events dead-letter --state state.db --requeue <transactionId> ...   # or --requeue-all
```

A requeued event goes back in the outbox under the same key and body, and the running bridge sends it. Requeue refuses an event that may already be stored once its first attempt is more than 23 hours old, because Revenium may no longer deduplicate its key and a resend could bill it twice. "May already be stored" means an earlier attempt got a timeout or network error, was cut off by a crash, or got a 408, `409 idempotency_key_in_progress`, 425, 429 or 5xx, even if a 4xx came after it, or the reason is `retry_window_expired`. `--force` sends such an event anyway, with a fresh window, and it may be billed twice. A requeued event that may already be stored and is still inside its window keeps its history, with or without `--force`: its window still runs from its first attempt, and if it is dead-lettered again the refusal still applies. An event that can't have been stored (a 4xx rejection of its first attempt, or never sent) starts a fresh window when it is requeued. A state file from 0.1.0 has its rejected and dropped events moved into the dead-letter table when it is opened, and the events 0.1.0 had already attempted count as attempted, with their window running from when they were queued. A state file written before the first-attempt time was recorded keeps the old, earlier rule for events already attempted: their window runs from when they were queued.

## Running alongside Revenium's own metering

The bridge meters only tool runs that nothing else meters. Three setups would count a tool run twice, under different keys, so Revenium's idempotency can't merge them:

- **`@meter_tool` / `meterTool` on the same function.** Revenium's Python and Node SDKs send their own tool event, with their own `transactionId`. Meter each tool one way. Either remove the decorator, or pass the tool's name to `--skip-tool` (repeat it for more) and the bridge never sends that tool.
- **hermes-revenium on the same host.** Its `post_tool_call` hook ships every Hermes tool call through `revenium meter tool-event`. If that Hermes also exports OTel spans to the collector, either keep its spans out of the bridge's file or `--skip-tool` its tools.
- **If Revenium starts metering `execute_tool` spans itself.** Today its OTLP endpoint skips them on purpose. If that changes, set `REVENIUM_TOOL_EVENTS_DISABLED=true`. `tail` and `once` then exit at once, without reading the input or sending. The state file is untouched. If you turn the bridge back on it resumes from where it stopped and sends every tool span written while it was off; if Revenium metered those itself, they are counted twice. Start from a fresh state file at the end of the input instead.

The bridge sends no model calls, so it never double-counts completions an SDK or Revenium's OTLP endpoint already meters.

## What it does not do

- It can't confirm what Revenium stored. A `201` means accepted; check the Revenium side for the result.
- It doesn't register tools. Register each `toolId` in Revenium's Tool Registry to price it.
- It doesn't create agentic jobs or report outcomes (see [Agentic jobs must exist first](#agentic-jobs-must-exist-first)).
- It reads OTLP/JSON lines from a file. It is not an OTLP receiver or a collector component.
- `once` mode sends every pending tool span when it finishes, so a tool whose agent span hasn't been written yet goes unattributed. Use `tail` for live input.
- It trusts its input. Any local process that can post to the collector's loopback receiver can create tool events.
- It bills only what reaches the collector. A span the app fails to export is never billed. With `opentelemetry-exporter-otlp-proto-http` 1.38.0 (SDK defaults), a refused connection is retried once at once, not with backoff, so a batch exported while the collector restarts is dropped by the app. In a soak, a collector restart of about 3 seconds lost 7 of 481 tool spans this way, before the bridge (see [VERIFICATION.md](VERIFICATION.md#upstream-loss-a-finding-about-the-otel-exporter-not-the-bridge)).
- Its state file only moves forward. Once this version has opened a state file, an older version can't start on it. Keep a copy of the file before an upgrade if you may need to roll back.

## Use

```bash
pip install .            # stdlib only at runtime; Python 3.10+
export REVENIUM_METERING_API_KEY=rev_mk_...         # same variable Revenium's SDKs read
# export REVENIUM_METERING_BASE_URL=https://...     # optional, as in the SDKs
revenium-tool-events tail --input /var/lib/otel/genai-traces.jsonl --state /var/lib/revenium-tool-events/state.db
revenium-tool-events once --input traces.jsonl --state /tmp/s.db --dry-run   # print events, send nothing
revenium-tool-events status --state /var/lib/revenium-tool-events/state.db       # counts, including dead letters
# --max-rps 50          share the key's 100 rps with an SDK
# --skip-tool lookup    a tool already metered by @meter_tool / meterTool
# REVENIUM_TOOL_EVENTS_DISABLED=true    switch the bridge off
```

### Collector recipe

[`collector/otel-collector.yaml`](collector/otel-collector.yaml) is for otelcol-contrib (tested with v0.139.0). On every span it:
- keeps an **allow-list** of attributes, each one named, and drops the rest: the GenAI identifiers, model, provider, token counts, finish reasons, temperature and HTTP status Revenium reads, `error.type`, and the `revenium.*` fields Revenium's OTLP ingest documents (organization, product, subscription, subscriber id and email, system fingerprint, agent, task, trace and transaction names, squad, job, and the operational fields). This removes content from any framework, including ones the recipe doesn't name;
- keeps nothing credential-shaped: `revenium.api_key`, `revenium.subscriber.credential.*` and any other `revenium.*` attribute not on the list are dropped;
- deletes every instrumentation scope attribute and clears `trace_state`;
- drops span events other than `exception`, and keeps only `exception.type` on those;
- blanks span status messages;
- maps `gen_ai.agent.name` to `revenium.agent.name`.

The strip runs with `error_mode: propagate`, so a failure drops the batch instead of passing it through unstripped. Two things are not stripped. Span names are not rewritten, so keep content out of them. Span links can't be: OTTL has no context for them, so a link's attributes and `trace_state` reach Revenium and the file as the producer wrote them. Neither reaches a tool event; the bridge reads neither.

The recipe sends every stripped span to Revenium's OTLP endpoint, which meters the model spans and skips the rest by design. It also writes the same spans to the file the bridge reads. The bridge doesn't rely on the recipe: run against raw, unstripped spans, it produces the same events.

The allow-list follows Revenium's [OTLP Integration](https://docs.revenium.io/integrations/otlp-integration) page as of 2026-11-05. Two things that page says Revenium reads are left out on purpose: `revenium.subscriber.credential.*` (a credential; if you attribute usage by credential, add it to the list yourself and send a key id or a hash, as Revenium advises, never the key), and `exception.message`, Revenium's first source for error details, which is free text, so Revenium gets `error.type` instead. `gen_ai.conversation.id` and `server.address`/`server.port`, kept by earlier versions of the recipe, are gone too: the page doesn't name them and the bridge doesn't read them. An attribute Revenium reads that the page doesn't name would be dropped the same way.

Sending: the base URL must be `https` (plain `http` only to a loopback host), may not contain credentials, and redirects are never followed, so the API key only goes where you point it.

## Verified live

Run on 2026-11-04 (on 9e5eaf6, an earlier commit; the recorded responses are in `tests/test_live_responses.py`) from a Linux host against `https://api.revenium.ai`, on a free-plan team, with a metering key (`rev_mk_`) for sending and a read-only key (`rev_rk_`) for reading back. The read-back used the platform API (`GET /profitstream/v2/api/sources/metrics/tool/events`, `/v2/api/tools`) and the analytics API (`/api/v2/analytics/top-tools-by-call-count`, `tool-success-rate`, `tool-latency`, `filter-options/*`).

**Confirmed:**
- **Acceptance.** All 11 events from the committed fixtures (7 ADK, 4 Strands) answered `201` with a signed `metered-event` (`id`, `signature`). The bridge marked all 11 sent, with no retries or dead letters.
- **Idempotency.** The same fixtures replayed with a fresh state file returned the original responses byte for byte, with the same `id`, `signature` and `created`. The raw, unstripped fixtures were replayed through the CLI with a fresh state file and also came back `201`, because they build the same bodies. Analytics counts each fixture tool once after all three runs.
- **`409 idempotency_key_mismatch`.** The same key with a different body gets this, with `error.code` as documented. The original event is the one kept, so counting the 409 as delivered is right.
- **Count, tool and outcome.** Analytics shows one call per fixture tool. `tool-success-rate` is 0% for the two failing tools (`search_hotels`, `charge_card`) and 100% for the rest. `tool-latency` matches the sent `durationMs`. Revenium leaves tools with `durationMs: 0` out of the latency figure.
- **Tool Registry.** Exactly one `CUSTOM` tool per `toolId` was auto-registered, priced at nothing (`pricing: null`), with no per-call rows.
- **No content.** Strings planted in the raw fixtures (an API key, a tool argument, an exception message) appear in no request body and in no response. Line items carry only tool, operation, charge, product, team and timestamps.
- **Rejections.** An unknown API key gets `403` (the bridge holds the outbox). A bad `agenticJobId`, a missing `timestamp` and malformed JSON get `400` (the bridge dead-letters them). The bridge's local check validates every body against the published schema before sending, so unknown fields and malformed timestamps never leave it.

**Sent but not verified on the server side:** `agent`, `traceId`, `agenticJobId`, `errorMessage` and `usageMetadata`. The read endpoints used here don't return them for tool events. One usage note: a job id on a tool event does not create the job, so create the job first if you want tool events attached to it.

**Not exercised live:** `429`, `5xx`, timeouts and `409 idempotency_key_in_progress` (the fake Revenium in the tests covers those). File rotation, `tail` mode under load, and 3-hour and 1-hour chaos soaks have since run live; see [VERIFICATION.md](VERIFICATION.md).

## Tests

The tests run on real spans. `fixtures/adk` and `fixtures/strands` hold JSONL captured through the recipe collector from Google ADK 2.13.0 and Strands Agents 1.63.0, driven by stub models, so no API key is needed. `fixtures/generate/` regenerates them. Each fixture has `raw.jsonl` (what the app emitted, planted secrets included) and `recipe.jsonl` (after the recipe; refreshed for the current recipe by replaying `raw.jsonl` through it). The runs include:
- parallel tool calls in one model turn;
- sub-agent fan-out (ADK `ParallelAgent`, ADK `AgentTool`, a Strands agent called from a tool);
- a failing tool.

They were exported in tiny batches, so tool spans arrive before the agent spans that own them.

```bash
uv run --extra test pytest -q                                            # the suite
uv run --extra test --with revenium-python-sdk --with respx python -m pytest -q    # plus parity with Revenium's own SDK (4 more tests)
```

To rerun the live soak and load checks against your own Revenium account, see [verification/RUNNING.md](verification/RUNNING.md).

What the tests check:
- every event is valid against the published schema, closed to unknown fields;
- every event uses only fields the SDK itself sends (its real POST, caught with respx), with the same JSON types;
- planted API keys, tool arguments, exception messages and status messages never reach the wire, the logs or the state file;
- the paths that could bill a tool run twice past Revenium's 24-hour window (an append mid-read taken for a truncation, a requeue, a requeue with `--force`, a crash after the POST, a key in progress, a long pass, `once` mode), each against a fake Revenium that forgets a key after 24 hours; and the ones that would bill it wrong (span times out of range, a tool name cut to its first word) (`tests/test_double_billing.py`);
- the sequences the property test below found, as fixed cases (`tests/test_property_regressions.py`): a timestamp rounded up to the next millisecond, a truncated file that regrew past the offset, a duplicate span a day later, an attempt cut off by a crash and then dead-lettered, a step back of the host clock;
- hostile input and state (`tests/test_hardening.py`): a deep parent chain, sentences and card numbers in names, rows planted in the outbox, the state file's mode and symlinks, an oversized line, the span table cap, a FIFO as input, and the collector recipe's allow-list against Revenium's documented attributes;
- one event per tool run, through a retried export, a full replay, a lost state file (deduplicated by a fake Revenium with the documented idempotency rules), a 503 retry, a crash mid-line and a crash between the POST and the sent mark;
- a poison event (5xx forever, a timeout, or a 4xx) doesn't stop the events behind it; a rejected event is dead-lettered with its status and logged by key only; a transient failure backs off and is stored exactly once; an outage or a 429 pauses sending; dead letters show in the CLI and can be requeued;
- a new line only re-checks the pending tool spans of its own traces;
- the right agent for each tool, including when the agent span arrives exports later and when agents nest;
- rejection of unknown operations and agent spans;
- no tokens or cost on a tool whose child is an LLM call;
- the exception class only on failure;
- Revenium's live responses, recorded 2026-11-04, classified as the bridge expects (`tests/test_live_responses.py`);
- Revenium's own rules for tool events (`tests/test_revenium_rules.py`): a UUIDv5 `transactionId` that is the `Idempotency-Key`, per-call `toolId`s held back, `agenticJobId` only when valid, an explicit `success`, `toolCallId` in `usageMetadata`, sends under 100 per second, a pause after sustained 4xx, `Retry-After` honoured, invalid bodies never sent, `--skip-tool`, the off switch, and the end-time `timestamp` the SDKs use.

### How it's tested

Two pieces carry the billing guarantee.

The first is a fake Revenium: a local HTTP server with Revenium's documented idempotency rules. It forgets a key 24 hours after it first stored it, on a clock the test controls, so a resend past that is stored, and billed, a second time. A double bill shows up as a count.

The second is a stateful property test (`tests/test_billed_once_property.py`, using Hypothesis). It drives the real bridge, state file and CLI through random sequences: real ADK and Strands spans written whole, in pieces and twice; rotations and in-place truncations; crashes before and after the POST and around each SQLite statement; timeouts that did and didn't land, 5xx, 429, 4xx and 409 answers; small clock steps, jumps past 24 hours and backward steps of the host clock; requeues with and without `--force`. After every step it checks that no tool run has been billed twice. Once the bridge settles, it checks that every tool run was billed exactly once, or is in the dead-letter table, or was in input this README says can be missed, and that each billed event has the tool, timestamp, duration, success and trace of its span, worked out from the raw span JSON rather than the bridge's own parser.

The suite runs it on a short profile that takes a few seconds. The long run:

```bash
HYPOTHESIS_PROFILE=long RTEB_PROP_EXAMPLES=20000 uv run --extra test pytest -q tests/test_billed_once_property.py --hypothesis-seed=121
```

On the current code, 2,000 runs of 60 steps each found nothing (see [VERIFICATION.md](VERIFICATION.md)). Longer campaigns on earlier commits found the 5 bugs in `tests/test_property_regressions.py`.

The suite was also put through mutation testing with mutmut. On aca39eb (the current runtime code, before the 4 requeue tests in db25a5e) it killed 78.0% of 2,985 mutants. Every survivor on the lines changed by the latest fix was triaged, and the real gaps got tests. See [VERIFICATION.md](VERIFICATION.md). Tests written from earlier mutation runs are in `tests/test_gaps_*.py`.

## License

MIT
