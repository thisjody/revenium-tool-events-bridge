# revenium-tool-events-bridge

This bridge bills each agent tool run in Revenium once, and that promise lives on a key. Every event goes to Revenium under an `Idempotency-Key` derived from its span, and Revenium answers a resend under a key it has seen with its first answer for 24 hours, then forgets the key. After the first live run against Revenium's API (2026-11-04) was accepted, deeper checking found paths that could put a tool run back on the wire after Revenium had forgotten its key, where it would be stored, and billed, a second time: a crash between the POST and the mark that says sent, a host clock stepped back, and a duplicate span exported more than a day later. Version 0.2.0 starts a 23-hour retry window at each event's first POST attempt, keeps sent keys for 30 days to drop late duplicates, and removes everything the promise doesn't need (see [What was found and fixed](VERIFICATION.md#what-was-found-and-fixed)).

## How it fits together

```
 AGENT FRAMEWORK (ADK, Strands, ...)
   |  OTel spans over OTLP, to a collector on the same host
   v
 OTEL COLLECTOR  (collector/otel-collector.yaml)
   |  strips content, then writes each export as one JSON line to a file; rotates it by rename
   v
 BRIDGE  revenium-tool-events tail --input <file> --state <state file>
   |  READ   follows the file from where it stopped; keeps names and ids, never prompts or arguments
   |  MATCH  holds each tool span until its agent's span arrives, or until --max-wait-seconds
   |  QUEUE  one event per tool run; its id is a hash of trace id + span id, its body built only from the spans;
   |         each line, its events and the file position are saved to the state file together
   |  SEND   each event under its own Idempotency-Key, at most 100 a second
   v
 REVENIUM  POST /meter/v2/tool/events
   |  accepted, or 409 "this key already holds an event"  --> marked sent
   |  5xx, 429, timeout, network error  --> retried, same key and body, until 23 h after the first try
   |  event refused (other 4xx)  --> dead-letter table, never resent
   |  wrong key or address (3xx, 401, 403, 404)  --> nothing is sent until it is fixed
   v
 READ-BACK  revenium-tool-events status: sent, waiting and dead-lettered counts from the state file.
            The soak harness reads Revenium's line items back and checks for one per tool run.

 COUNTED ONCE
   A span read twice (a retried export, a line read again after a crash) gets the same id: one event.
   A crash after a POST, before it is marked sent: resent with the same key and body; Revenium replays it.
   Ids stay in the state file for 30 days, so a duplicate span that arrives later is not sent again.

 REPLAY WITH LOST STATE
   A new state file reads the input from the start and builds the same ids and the same bodies.
   Within Revenium's 24 hours, the same key and body get Revenium's first answer back; nothing new is stored.
   The same key with a different body (an agent now known) gets a 409, which the bridge counts as sent.
   After 24 hours Revenium has forgotten the key, and the event is stored again.
```

- **The framework emits spans as it already does.** Nothing is added to the agent.
- **The collector writes them to a file.** The recipe strips content first. The bridge doesn't depend on that: it
  reads only the names and ids it needs either way.
- **A tool run waits for its agent.** Agent spans end after their tools, so a tool span is held until its agent's
  span arrives. If the wait runs out, it is sent without an agent.
- **The id comes from the span itself.** The same span always makes the same id, whichever run of the bridge
  reads it, and the same spans make the same body. That is what lets Revenium recognise a resend.
- **The state file is the bridge's memory.** One SQLite file holds the read position, waiting spans, the outbox
  and the ids already sent. After a crash, at most the line being read is read again.
- **Sending is one event at a time.** A failing event waits its own turn and the rest go out. The first attempt is
  recorded before the POST, so the 23-hour retry window holds across a crash.
- **Revenium's 24-hour idempotency is the backstop.** It is what deduplicates a replay after the state file is
  lost. The bridge stops resending an hour inside it.
- **The bridge never reads Revenium back.** `status` shows what it sent and what it set aside; checking what
  Revenium stored is a separate step (see [Verified live](#verified-live)).

## How it was verified

[VERIFICATION.md](VERIFICATION.md) records what ran, on which commit, what it showed, what it doesn't cover, and the mistakes in our own testing. It covers `a3be530`, whose runtime code is `0597bbf`'s, and every later commit touches only tests, `verification/` and docs. The billing guarantee rests on a fake Revenium that forgets a key 24 hours after storing it, on a clock the test controls, and a stateful property test that drives the real bridge through crashes, rotations, timeouts, server errors and clock jumps and checks after every step that nothing was billed twice: 2,000 runs of up to 60 steps on this version's runtime, nothing found. Around those: the suite on Python 3.10 to 3.13, mutation testing, a security scan, blind whole-tree reviews (the last found no path that bills an event twice; what it did find is under [Known limits](#known-limits) or where this README describes that behaviour), and soaks and a load test against the real API, where two one-hour chaos soaks billed 970 of 970 and 978 of 978 exactly once, and a three-hour chaos soak sent 2,671 events once, each answered 201, of which Revenium shows a line item for 2,670: the one without is the first event of a tool name new to Revenium, sent with the right body and counted in Revenium's analytics (see [Known limits](#known-limits)).

## What it meters

Meter agent tool runs in Revenium from the OpenTelemetry spans your agent framework already emits.

Revenium's OTLP endpoint meters model calls. It skips `execute_tool`, `invoke_agent` and `create_agent` spans on purpose, because they are not LLM calls ([OTLP Integration](https://docs.revenium.io/integrations/otlp-integration)). That leaves tool runs unmetered for anyone whose only instrumentation is OTel. This bridge fills that gap. It reads `execute_tool` spans and posts one event per tool run to Revenium's tool events API (`POST /meter/v2/tool/events`), attributed to the agent that ran the tool.

**Status:** accepted by Revenium's live API (2026-11-04). Every event from the ADK and Strands fixtures was accepted, a replay with lost state was deduplicated, and the read-back matches on tool, success and count. See [Verified live](#verified-live) for exactly what was and wasn't confirmed. Every event also validates against Revenium's published `ToolEventMetadataResource` schema, closed to unknown fields.

## Lineage

Built fresh, in the shape of [`revenium/ark-revenium-bridge`](https://github.com/revenium/ark-revenium-bridge). Like that bridge, it reads the OTel Collector's `file` exporter output and posts to Revenium. Ark's bridge meters LLM spans; this one meters the tool spans beside them.

It is built to the contract in [`revenium/revenium-mlflow-sdk`](https://github.com/revenium/revenium-mlflow-sdk):
- `metering/tools.py` asks for exactly one event per logical tool execution, keyed by default on `(trace_id, span_id)`;
- `tracing/eligibility.py` keeps `execute_tool` and `invoke_agent` out of the completion path, to avoid double counting.

It is offered as input to that SDK's Phase 5 (tool metering), for frameworks that emit OTel GenAI spans directly rather than through MLflow.

## What it does

Keep sending model spans to Revenium however you already do; the bridge and its recipe handle tool runs only.

- **Selects tool runs by a positive allow-list.** A span is a tool run only if `gen_ai.operation.name` is exactly `execute_tool` and it names a tool with an identifier. Other operations are never emitted, whether known or not: `chat`, `generate_content`, `embeddings`, `invoke_agent`, `create_agent`, `invoke_workflow`, `execute_event_loop_cycle`, or anything new. The span name alone doesn't count. A `gen_ai.tool.name` that isn't an identifier, such as `Read website content`, is never cut down to its first word, which would bill different tools under one name. It is set aside, and the tool is named from the span name instead (`execute_tool read_website` bills as `read_website`); if that isn't an identifier either, the span is not sent and is logged. ADK's `(merged tools)` placeholder span is not a tool run, since each parallel call also has its own span and counting the wrapper would double-bill.
- **Attributes each tool run to its agent.** The agent is the nearest `invoke_agent` ancestor. A nested agent run inside a tool, such as an ADK `AgentTool` or a Strands agent-as-tool, gets its own agent. Agent spans are read for their name and for the job, organization and product they carry, and are never emitted. Agent spans end after the tools they run, so they usually arrive in a later export. The bridge holds a tool span until its agent span arrives, or until `--max-wait-seconds` (default 900), and then sends it without an agent. A tool span that names its own agent waits the same way, for the job, organization and product its ancestors carry, and keeps its own agent name. A wait doesn't end while the bridge has input it hasn't read yet: after a restart, the backlog is read before any wait can run out. If the input can't be read to its end, a wait ends after 10 times `--max-wait-seconds` at most. When a wait ends with an ancestor still missing, the tool keeps the job, organization and product found on the ancestors that did arrive. The walk up the parent chain stops after 64 ancestors, so a tool nested deeper than that under its agent is sent without one.
- **Sends one event per tool run.** `transactionId` is `uuid5(namespace, "<trace_id>:<span_id>")`. The body is canonical JSON built only from the span, its ancestors and its resource. Every send carries `Idempotency-Key: <transactionId>`. The bridge keeps a sent flag per event in SQLite. If that state is lost and the input is replayed within Revenium's 24-hour window, Revenium replays its first answer for the same key and body ([Idempotency](https://docs.revenium.io/integrations/idempotency)). A replay that resolves differently gets `409 idempotency_key_mismatch`, for example a tool sent unattributed after a timeout and replayed later with its agent. The bridge counts that as delivered, because Revenium already holds an event for that tool run. A span exported again later, by a retried export or a replayed batch, maps to the same key. The bridge keeps the key of every sent or dead-lettered event for 30 days from when it was queued, so a duplicate that arrives past Revenium's 24 hours is not sent again.
- **Crash-safe.** Each input line, its pending tool spans, its finished events and the new file offset are committed in one SQLite transaction. A crash replays at most one line. Events not yet marked sent are re-sent under the same key. The first attempt is recorded before its POST, so an event whose POST landed just before the process died is still under the [retry window](#delivery-and-the-dead-letter-table) when the bridge restarts, and still counts as attempted if it is dead-lettered later. The state file is created owner-only (`0600`), and is never opened through a symlink.
- **One bad event never stops metering.** See [Delivery](#delivery-and-the-dead-letter-table).
- **Fails open.** Lines that aren't JSON, malformed exports, lines over 16 MiB (newline included) and spans whose `traceId` or `spanId` can't be read are skipped and logged, each on its own (a span by its readable ids only), and the bridge moves on. A tool span whose start or end time is missing, out of range or reversed is dropped and logged, never sent with a made-up date or duration. Skipped lines and dropped spans show only in the log, not in `status`. The bridge runs beside the process that produced the spans and never raises into it.
- **Follows rename rotation.** The input is read through an open handle, like `tail -F`. When the collector rotates the file (it renames it and starts a new one, the only rotation supported), the bridge reads the old file to its end before switching to the new one. A long backlog doesn't hold that up: a sending pass hands back every 5 seconds (`flush_seconds`), so the input is read again between slices. Two rotations between two reads of the input would skip the middle file: inside one POST (bounded by its timeouts), or while one long read of a very large file is in progress; the shipped recipe rotates at 100 MB, tens of thousands of events apart. If the file is replaced while the bridge is stopped, the new file is read from the start, and lines written to the old file after the bridge's last read are missed. `copytruncate` is not supported: a file truncated in place and written past the old offset before the bridge looks is read from that offset, and the lines before it are never billed. A file found shorter than the bridge's stored offset is logged and read from the start; the `Idempotency-Key` covers lines read again within Revenium's 24 hours. The file is known by its inode, so a stopped bridge that comes back to a new file on a reused inode, already longer than the stored offset, misses that file's first lines the same way. The input must be a regular file; a FIFO, device or socket is refused.
- **Stops cleanly and keeps one connection.** SIGTERM or SIGINT is honoured between POSTs, even with a backlog of events to send; what's still due goes out on the next start. Input is read to its end before the signal is seen, so a large unread input, after a long stop, delays the exit. `tail` is the only run mode. POSTs reuse one kept-alive connection, and each connect and read times out after 10 seconds. There is no proxy support.
- **Bounded.** The bridge keeps up to 1,000,000 span skeletons for attribution, for up to 24 hours. Beyond that the oldest are forgotten, with a log line, and a tool span whose agent span was forgotten is sent without an agent after its wait. The keys of events that have left the outbox are kept for 30 days from when each was queued, to drop late duplicates. During an outage the outbox grows on disk without bound: no queued event is dropped to save space. An outage longer than 23 hours does lose events, through the retry window (a [known limit](#known-limits)).

### What an event carries

| Field | From |
|---|---|
| `transactionId` | `uuid5` of trace id + span id. Revenium parses it as a UUID; an OTel span id isn't one. Also the `Idempotency-Key` |
| `toolId` | `gen_ai.tool.name`, or the tool named in the span name when that attribute is missing or isn't an identifier (see [Keep `toolId` low-cardinality](#keep-toolid-low-cardinality)) |
| `operation` | `"execute"` (the SDK's default) |
| `durationMs` | span end minus start |
| `timestamp` | span end, in milliseconds: when the call finished, as Revenium's Python, Node and Go SDKs stamp it |
| `success` | always sent, `true` or `false`: span status is not ERROR and the span has no `error.type`. The status code is read as an integer or an enum name in any case, with or without `STATUS_CODE_` (`ERROR`, `error`, `STATUS_CODE_ERROR`); a status code that is there but can't be read counts as ERROR and is logged, so it never bills as a success |
| `errorMessage` | on failure only: the exception **class**, `error.type` or, on a failed span, `exception.type` from its exception event; otherwise `"error"` |
| `agent` | span's own `revenium.agent.name`/`gen_ai.agent.name`, else nearest `invoke_agent` ancestor's, else resource `revenium.agent.name` |
| `agenticJobId`, `organizationName`, `productName` | `revenium.job.id`, `revenium.organization.name`, `revenium.product.name`: the first found on the span or its ancestors, up to and including the nearest `invoke_agent` span; otherwise the resource. `agenticJobId` is sent only when the whole value matches Revenium's pattern (the rule `revenium-python-sdk` applies); otherwise it's left out and the event still goes |
| `traceId` | the OTel trace id, to line up with completions in Trace Analytics |
| `usageMetadata` | `spanId`, plus `toolType`, `toolCallId`, `agentId` and `instrumentationScope` when present |

### Keep `toolId` low-cardinality

Revenium registers every `toolId` it hasn't seen as a new tool priced at $0 (Revenium's ticket BACK-5127, named in its [`revenium-mcp`](https://github.com/revenium/revenium-mcp) server). Strict ingestion doesn't cover tools. So a `toolId` that carries a per-call value, such as an argument, a URL, a call id or a timestamp, adds a registry row per call, and every one of those calls is metered at $0.

`toolId` is `gen_ai.tool.name`, or, when that is missing or isn't an identifier, the tool named in the span name (`execute_tool <name>`), and nothing else: never arguments, never `gen_ai.tool.call.id` (that goes in `usageMetadata.toolCallId`). Name tools the way you'd register them, one name per priced tool, and register each name in the Tool Registry before it's sent. As a guard, a tool event whose `toolId` contains a URL, a UUID, a hex id of 16 or more characters with at least one digit, or a number of 8 or more digits is not sent. It goes to the dead-letter table with reason `dynamic_tool_id` and is never sent; give the tool a stable name.

### Agentic jobs must exist first

[hermes-revenium](https://github.com/revenium/hermes-revenium), Revenium's cost-tracking plugin for the Hermes agent, learned that Revenium creates a job for any `agenticJobId` it hasn't seen, with an empty name and type that the job's real create later can't set (it gets a 409). That was through completions. For tool events, the live run saw the opposite: a tool event naming an unseen job was accepted (201) and no job was created (`GET /v2/api/jobs/{id}` still answered 404 three minutes later). Either way, the event doesn't land on a job that doesn't exist. This bridge doesn't create jobs. Set `revenium.job.id` only on spans whose job your code has already created with Revenium's jobs API. Otherwise leave it unset and the tool events go without a job.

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
| 400, 413, 422, other 409s and other 4xx | moved to the **dead-letter table** with its HTTP status, error code and reason `rejected`, logged by event key | continues; five with no successful send between them pause the pass |
| 5xx, 408, 425, `409 idempotency_key_in_progress`, a timeout or network error | retried later under the same `Idempotency-Key` and body, with its own backoff (1 s, 2 s, 4 s ... up to 5 minutes) | continues |
| an interim 1xx answer (such as `103 Early Hints`) | retried later, as above, on a new connection | continues |
| 429 | retried later, as above | pauses this pass; the bridge backs off |
| a 3xx, 401, 403 or 404 (wrong address or key, for every event) | kept | pauses; the bridge backs off up to 5 minutes, or longer if a `Retry-After` asks (capped at an hour) |

Five transient failures in a row read as an outage, not a bad event, and pause the pass too, so the bridge doesn't hammer an endpoint that's down. A single failing event never slows the rest.

**Staying inside Revenium's limits** ([Rate Limits](https://docs.revenium.io/integrations/rate-limits)):
- Sends are paced to 100 per second, Revenium's per-key ceiling on `/meter/v2/**`. The rate is fixed; if an SDK meters completions under the same key, give the bridge its own key.
- Five 4xx rejections with no successful send between them pause the pass. Revenium puts a key with sustained 4xx into a cooldown that doubles up to an hour, and that would also slow the key's completion metering.
- Every pause waits at least as long as Revenium's `Retry-After`, and a retried event waits at least that long too.
- Every event is checked locally before it is sent: the published schema's fields and types, the required `toolId` and `timestamp`, the `agenticJobId` pattern, an explicit `success`, and a UUID `transactionId` that equals the `Idempotency-Key`. Each is also checked against what the bridge itself builds: no `costUsd`, `subscriberCredential` or `workflowId`, identifiers where it writes identifiers, names where it writes names, and nothing in `usageMetadata` but its five ids. A row put in the outbox by anything else fails here. An event that fails is never sent. It goes to the dead-letter table with reason `invalid`, so a bad body can't put the key into that cooldown.

An event also goes to the dead-letter table when:
- it is still failing transiently 23 hours after its first POST attempt (reason `retry_window_expired`). A connection that failed before reaching Revenium counts as an attempt, so a long outage expires events too (a [known limit](#known-limits)). The window starts there, not when the event was queued: an event that waited a day behind a refused key or a backlog, never tried before, still gets its full 23 hours of retries. A refusal doesn't pause a window that has already started: if a key or address is refused for 23 hours, events that were already retrying when it began are dead-lettered (`retry_window_expired`) and never billed. Revenium deduplicates a resend under the same key for 24 hours from when it stores it, and nothing can be stored before that first POST, so retrying past that could store a second event if an earlier attempt landed unseen. The bridge stops an hour short because it measures the window on the host's clock: after a clock stepped back by up to an hour, or a slow last POST, a resend still lands inside Revenium's 24 hours. A larger step is a [known limit](#known-limits). The window is checked when a pass starts and again just before each POST, so a long pass can't carry an event past it. This holds for an attempt cut off by a crash too. A `3xx`, `401`, `403` or `404` stores nothing, so it doesn't start the window and doesn't count as an attempt;
- it fails the local check before sending (reason `invalid`) or its `toolId` looks per-call (reason `dynamic_tool_id`). Neither was ever sent.

Revenium's validation errors carry no `error.code`, so for a 400 the recorded code names the field it refused, `invalid.<field>` or `missing.<field>` (for example `invalid.agenticJobId`, `missing.timestamp`), never the server's message. Dead-letter rows keep no event body. Logs and `status` show only the event key, status, code, reason, attempt count and times. The table is capped at 100,000 rows, oldest forgotten first, with a log line.

```bash
revenium-tool-events status --state state.db
# {"dead_letter": 1, "pending": 0, "ready": 2, "retrying": 1, "sent": 40}   then up to 100 dead-lettered events, one JSON line each
```

Dead-lettered events can't be requeued: nothing sends them again.


## Running alongside Revenium's own metering

The bridge meters only tool runs that nothing else meters. Three setups would count a tool run twice, under different keys, so Revenium's idempotency can't merge them:

- **`@meter_tool` / `meterTool` on the same function.** Revenium's Python and Node SDKs send their own tool event, with their own `transactionId`. Meter each tool one way. Either remove the decorator, or pass the tool's name to `--skip-tool` (repeat it for more) and the bridge never sends that tool.
- **hermes-revenium on the same host.** Its `post_tool_call` hook ships every Hermes tool call through `revenium meter tool-event`. If that Hermes also exports OTel spans to the collector, either keep its spans out of the bridge's file or `--skip-tool` its tools.
- **If Revenium starts metering `execute_tool` spans itself.** Today its OTLP endpoint skips them on purpose. If that changes, stop the bridge's service. If you start it again it resumes from where it stopped and sends every tool span written while it was off; if Revenium metered those itself, they are counted twice. Start from a fresh state file at the end of the input instead.

The bridge sends no model calls, so it never double-counts completions an SDK or Revenium's OTLP endpoint already meters.

## What it does not do

- It can't confirm what Revenium stored. A `201` means accepted; check the Revenium side for the result.
- It doesn't register tools. Register each `toolId` in Revenium's Tool Registry to price it.
- It doesn't create agentic jobs or report outcomes (see [Agentic jobs must exist first](#agentic-jobs-must-exist-first)).
- It reads OTLP/JSON lines from a file. It is not an OTLP receiver or a collector component.
- It trusts its input. Any local process that can post to the collector's loopback receiver can create tool events.
- It bills only what reaches the collector. A span the app fails to export is never billed. With `opentelemetry-exporter-otlp-proto-http` 1.38.0 (SDK defaults), a refused connection is retried once at once, not with backoff, so a batch exported while the collector restarts is dropped by the app. In the rehearsal soak on this version, a collector restart lost 9 of 481 tool spans this way, before the bridge (see [VERIFICATION.md](VERIFICATION.md#upstream-loss-a-finding-about-the-otel-exporter-not-the-bridge)).
- It opens only a state file it created. A state file written by any other version is refused, with an error naming the file, and is never read or changed: move it aside and start with a new one. A new state file reads the input from its start, so move the input aside too (or start the collector on a new file); otherwise lines already billed more than 24 hours ago are billed again.

## Known limits

Each of these was found in review and left in place on purpose, to keep the bridge small. "Line item" is the per-call row Revenium stores; "analytics" is the call counts and rates Revenium computes from what it accepts. In the live acceptance run (11/4), the same event body sent twice with no idempotency to deduplicate it, as after Revenium forgets a key, left one line item, because line items are kept per `transactionId`, but analytics counted the call twice. Events with different `transactionId`s are separate line items.

- **Two layers of instrumentation on one tool call bill it once per layer.** If both an agent framework's tool span and MCP `tools/call` spans (client, server, or both) set `gen_ai.operation.name` to `execute_tool`, each span is billed as its own event, with its own `transactionId`: up to three line items for one call. The OpenTelemetry MCP conventions allow this, and ask MCP instrumentation to skip its span only when it can detect outer GenAI instrumentation. Mark tool calls as `execute_tool` on one layer only. `--skip-tool` can't separate the layers, because they share a tool name. `tests/test_mcp_nested.py` shows the behaviour.
- **A host clock stepped back by more than an hour.** The 23-hour retry window runs on the wall clock. If the clock steps back by more than an hour while an event that may already have landed keeps failing, it can be resent after Revenium's 24 hours. The result is one line item and a double count in analytics. Run the bridge on a host whose clock is disciplined (NTP slewing, no large steps, no restore from an old VM snapshot while it runs).
- **A host clock stepped forward while tools wait for their agent.** The attribution wait runs on the wall clock, too. A forward step longer than `--max-wait-seconds` (default 900) sends every tool span then waiting without the agent, job, organization and product its later agent span would have given it, and they are never corrected. A step of more than 24 hours also forgets the agent spans already seen. Nothing is billed twice; those line items just lack attribution. A forward step of 23 hours or more also closes the retry window of every event then retrying: they are dead-lettered (`retry_window_expired`), logged and shown in `status`, and never billed.
- **A dropped connection, then an endpoint-wide refusal lasting more than a day.** If a POST lands but the reused connection drops before the answer, the bridge resends at once. If that resend gets a `3xx`, `401`, `403` or `404`, the bridge treats the event as not yet stored and doesn't start its 23-hour window. If the refusal then lasts more than 24 hours, the resend after it can double-count that one event in analytics. Fix a wrong key or address within a day.
- **An outage longer than 23 hours loses events.** The retry window starts at an event's first POST attempt, even one whose connection was refused or whose address didn't resolve, so nothing reached Revenium. If Revenium stays unreachable for more than 23 hours, the events first tried in the early part of the outage are dead-lettered (`retry_window_expired`): logged, visible in `status`, but never billed, and there's no way to resend them. Nothing is billed twice. The soaks tested a 10-minute outage. A failure on the bridge's own side that never clears, such as a TLS certificate the host doesn't trust, is retried the same way and ends the same way.
- **A wrong address can dead-letter events.** 3xx, 401, 403 and 404 hold the whole outbox. Any other 4xx except 408, 425, 429 and a 409 carrying one of Revenium's two idempotency codes is read as Revenium refusing that one event, which is dead-lettered and can't be resent. A base URL or a gateway that answers every request with, say, 405 or 415 moves events into the dead-letter table. Check `status` after changing the address.
- **A collector killed mid-line loses the next line.** The bridge reads only whole lines. If the collector dies partway through a line and appends to the same file after it restarts, its next line joins the partial one, and the bridge skips the joined line as not JSON: logged, not shown in `status`, and the tool runs in both are never billed.
- **Moving an old state file aside loses what it still held.** When a new version refuses a state file, events still queued or waiting for their agent in it are not carried over. With the input moved aside too, as the refusal message says, they are never billed, and nothing records them.
- **Revenium can drop the line item for a new tool's first event (seen twice, on Revenium's side).** In the 11/4 live run, the first events a new team received were accepted (`201`) and counted in analytics but got no line item. In the 3-hour soak, one event of a tool name Revenium hadn't seen before did the same, 14 seconds into the run; the bridge had sent it once with the right body. The bridge can't see or repair this. See [VERIFICATION.md](VERIFICATION.md#a-note-on-revenium-line-items).
- **A proxy is ignored.** `HTTPS_PROXY` and `HTTP_PROXY` are not used and nothing warns about them. On a host that can reach Revenium only through a proxy, every POST fails as a network error, retries for 23 hours and is dead-lettered (`retry_window_expired`): visible in `status`, but not billed.
- **A dead address costs 10 seconds a connect.** Each connect and read times out after 10 seconds, so if `api.revenium.ai` resolves to an address that doesn't answer, each new connection to it costs up to 10 seconds. That slows sending; it doesn't change what is billed.
- **A long stop loses rotated input.** The recipe keeps 3 rotated files (`max_backups: 3`). If the bridge is stopped, or refusing to start, for longer than it takes the collector to fill and rotate 4 files, the oldest are deleted before the bridge reads them, and those tool runs are never billed.
- **Inputs the collector doesn't write.** The bridge reads the collector's own JSON output. Other producers can hit these:
  - an attribute value of `null` (`{"stringValue": null}`) is read as the text `None`, which can bill a tool named `None`, a success as a failure, or `None` as its agent, job, organization or product;
  - one attribute whose key is a list or an object, or, on a failed span with no `error.type`, exception-event attributes that are a single number, drops every span in that export line, not just its own;
  - span and trace ids in unpadded or URL-safe base64 are skipped and logged (the collector writes hex).
- **`status` against a busy state file.** `status` opens the state file the way the bridge does, which takes a write lock. If the running bridge holds a write for more than 5 seconds, `status` exits with a Python traceback; run it again. It changes nothing.
- **A state file that isn't SQLite.** If `--state` points at a file that isn't a SQLite database, the bridge exits with a Python traceback instead of the "refused" message. It sends nothing and leaves the file as it was.

## Use

```bash
pip install .            # stdlib only at runtime; Python 3.10+
export REVENIUM_METERING_API_KEY=rev_mk_...         # same variable Revenium's SDKs read
# export REVENIUM_METERING_BASE_URL=https://...     # optional, as in the SDKs
revenium-tool-events tail --input /var/lib/otel/genai-traces.jsonl --state /var/lib/revenium-tool-events/state.db
revenium-tool-events status --state /var/lib/revenium-tool-events/state.db       # counts and dead letters
# --skip-tool lookup    a tool already metered by @meter_tool / meterTool
# --max-wait-seconds 900    how long a tool span waits for its agent span
```

There are no other flags: the send rate (100/s) and the poll interval (1 s) are fixed. To switch the bridge off, stop its service.

### Collector recipe

[`collector/otel-collector.yaml`](collector/otel-collector.yaml) is for otelcol-contrib (tested with v0.139.0). It has one pipeline: the OTLP receiver, the content-stripping processors and the file exporter the bridge reads, rotating by rename. On every span it:
- keeps an **allow-list** of attributes, each one named or matched by one narrow pattern (`gen_ai.usage.*_tokens`), and drops the rest. The list holds every attribute the bridge reads (the GenAI identifiers, `error.type` and the `revenium.*` attribution fields), among others. This removes content from any framework, including ones the recipe doesn't name;
- keeps nothing credential-shaped: `revenium.api_key`, `revenium.subscriber.credential.*` and any other `revenium.*` attribute not on the list are dropped;
- deletes every instrumentation scope attribute and clears `trace_state`;
- drops span events other than `exception`, and keeps only `exception.type` on those;
- blanks span status messages.

The strip runs with `error_mode: propagate`, so a failure drops the batch instead of passing it through unstripped. Two things are not stripped. Span names are not rewritten, so keep content out of them. Span links can't be: OTTL has no context for them, so a link's attributes and `trace_state` reach the file as the producer wrote them. Neither reaches a tool event; the bridge reads neither. The bridge doesn't rely on the recipe: run against raw, unstripped spans, it produces the same events.

The recipe doesn't send model spans to Revenium; keep doing that however you already do.

Sending: the base URL (`REVENIUM_METERING_BASE_URL`) must be `https` (plain `http` only to a loopback host), may not contain credentials, and redirects are never followed, so the API key only goes where you point it. There is no proxy support.

## Verified live

Run on 2026-11-04 (on 9e5eaf6, an earlier commit; the recorded responses are in `tests/test_live_responses.py`, and the rest of the run's record is kept outside this repo because it holds the test account's details) from a Linux host against `https://api.revenium.ai`, on a free-plan team, with a metering key (`rev_mk_`) for sending and a read-only key (`rev_rk_`) for reading back. The read-back used the platform API (`GET /profitstream/v2/api/sources/metrics/tool/events`, `/v2/api/tools`) and the analytics API (`/api/v2/analytics/top-tools-by-call-count`, `tool-success-rate`, `tool-latency`, `filter-options/*`).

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

The tests run on real spans. `fixtures/adk` and `fixtures/strands` hold JSONL captured through the recipe collector from Google ADK 2.13.0 and Strands Agents, driven by stub models, so no API key is needed. `fixtures/generate/` regenerates them. Each fixture has `raw.jsonl` (what the app emitted, planted secrets included) and `recipe.jsonl` (after the recipe; captured with the previous recipe, which also copied `gen_ai.agent.name` to `revenium.agent.name`; the bridge reads either, so the events are the same). The runs include:
- parallel tool calls in one model turn;
- sub-agent fan-out (ADK `ParallelAgent`, ADK `AgentTool`, a Strands agent called from a tool);
- a failing tool.

They were exported in tiny batches, so tool spans arrive before the agent spans that own them.

```bash
uv run --extra test pytest -q                                            # the suite
```

To rerun the live soak and load checks against your own Revenium account, see [verification/RUNNING.md](verification/RUNNING.md).

What the tests check:
- every event is valid against the published schema, closed to unknown fields;
- planted API keys, tool arguments, exception messages and status messages never reach the wire, the logs or the state file;
- the paths that could bill a tool run twice past Revenium's 24-hour window (an append mid-read taken for a truncation, a crash after the POST, a long pass), each against a fake Revenium that forgets a key after 24 hours; and the ones that would bill it wrong (span times out of range, a tool name cut to its first word) (`tests/test_double_billing.py`);
- the sequences the property test below found, as fixed cases (`tests/test_property_regressions.py`): a timestamp rounded up to the next millisecond, a duplicate span a day later, a step back of the host clock;
- hostile input and state (`tests/test_hardening.py`): a deep parent chain, sentences and card numbers in names, rows planted in the outbox, the state file's mode and symlinks, an oversized line, the span table cap, a FIFO as input, and the collector recipe's allow-list against what the bridge reads;
- one event per tool run, through a retried export, a full replay, a lost state file (deduplicated by a fake Revenium with the documented idempotency rules), a 503 retry, a crash mid-line and a crash between the POST and the sent mark;
- a poison event (5xx forever, a timeout, or a 4xx) doesn't stop the events behind it; a rejected event is dead-lettered with its status and logged by key only; a transient failure backs off and is stored exactly once; an outage or a 429 pauses sending; dead letters show in `status`;
- a new line only re-checks the pending tool spans of its own traces;
- the right agent for each tool, including when the agent span arrives exports later and when agents nest;
- rejection of unknown operations and agent spans;
- no tokens or cost on a tool whose child is an LLM call;
- the exception class only on failure;
- Revenium's live responses, recorded 2026-11-04, classified as the bridge expects (`tests/test_live_responses.py`);
- Revenium's own rules for tool events (`tests/test_revenium_rules.py`): a UUIDv5 `transactionId` that is the `Idempotency-Key`, per-call `toolId`s held back, `agenticJobId` only when valid, an explicit `success`, `toolCallId` in `usageMetadata`, sends under 100 per second, a pause after sustained 4xx, `Retry-After` honoured, invalid bodies never sent, `--skip-tool`, and the end-time `timestamp` the SDKs use.

### How it's tested

Two pieces carry the billing guarantee.

The first is a fake Revenium: a local HTTP server with Revenium's documented idempotency rules. It forgets a key 24 hours after it first stored it, on a clock the test controls, so a resend past that is stored, and billed, a second time. A double bill shows up as a count.

The second is a stateful property test (`tests/test_billed_once_property.py`, using Hypothesis). It drives the real bridge, state file and `status` through random sequences: real ADK and Strands spans written whole, in pieces and twice; rename rotations; crashes before and after the POST and around each SQLite statement; timeouts that did and didn't land, 5xx, 429, 4xx and 409 answers; small clock steps, jumps past 24 hours and backward steps of the host clock. After every step it checks that no tool run has been billed twice. Once the bridge settles, it checks that every tool run was billed exactly once, or is in the dead-letter table, or was in input this README says can be missed, and that each billed event has the tool, timestamp, duration, success and trace of its span, worked out from the raw span JSON rather than the bridge's own parser.

The suite runs it on a short profile that takes a few seconds. The long run:

```bash
HYPOTHESIS_PROFILE=long RTEB_PROP_EXAMPLES=20000 uv run --extra test pytest -q tests/test_billed_once_property.py --hypothesis-seed=121
```

On 92f5425, which has this version's runtime, 2,000 runs of up to 60 steps each found nothing (see [VERIFICATION.md](VERIFICATION.md)). Longer campaigns on earlier commits found the bugs in `tests/test_property_regressions.py`.

The suite was also put through mutation testing with mutmut. On 92f5425, which has this version's runtime, it killed 77.6% of 2,474 mutants. Every survivor on a line changed since 0.1.x was triaged, and the gaps that could change a bill got tests that kill them. See [VERIFICATION.md](VERIFICATION.md). Tests written from earlier mutation runs are in `tests/test_gaps_*.py`.

The story behind this repo is on epistemic.sh: [revenium-tool-events-bridge](https://epistemic.sh/repos/revenium-tool-events-bridge/). It opens from
[what it can't do](https://epistemic.sh/repos/what-it-cant-do/), which ties this repo to the others.

## Feedback

Corrections are wanted, on the exactly-once billing paths most of all: any sequence of crashes, retries, rotations or clock changes that bills a tool run twice, or loses one this README doesn't say can be missed. `VERIFICATION.md` ends with where we'd look next.

- Open an issue on this repository, one point per issue, citing the section of `VERIFICATION.md` or the file and line. A one-line "a crash between ... and ... resends after Revenium forgets the key, because ..." is enough.
- If something does not run, paste the command and the output.
- If a statement here reads stronger than its evidence, say which one. That is the most useful kind.

Every correction is fixed with a failing check first where one is possible, and is credited in `VERIFICATION.md` unless you ask otherwise.

## License

MIT
