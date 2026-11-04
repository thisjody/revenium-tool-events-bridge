"""End to end over real framework spans (fixtures/<framework>/{raw,recipe}.jsonl).

raw.jsonl is what the app exported, content and planted secrets included.
recipe.jsonl is the same spans after collector/otel-collector.yaml. Each line
is one export: the fixtures were generated with tiny batches, so tool spans
arrive before the agent spans that own them.
"""

import json

import pytest

from conftest import assert_valid_event, fixture_lines, run_lines
from revenium_tool_events.events import is_tool_run
from revenium_tool_events.otlp import iter_spans

# toolId -> (agent, success, errorMessage)
EXPECTED = {
    "adk": {
        "get_weather": ("weather_agent", True, None),
        "get_time": ("weather_agent", True, None),
        "lookup_account": ("weather_agent", True, None),
        "search_flights": ("flights_agent", True, None),
        "search_hotels": ("hotels_agent", False, "ValueError"),
        "reserve_table": ("booking_agent", True, None),  # inside the AgentTool run
        "booking_agent": ("concierge", True, None),      # the AgentTool call itself
    },
    "strands": {
        "fetch_invoice": ("billing_agent", True, None),
        "charge_card": ("billing_agent", False, "RuntimeError"),
        "web_lookup": ("researcher", True, None),       # sub-agent run inside a tool
        "ask_researcher": ("planner", True, None),
    },
}
CASES = [(fw, kind) for fw in EXPECTED for kind in ("raw", "recipe")]


@pytest.mark.parametrize("framework,kind", CASES)
def test_one_valid_attributed_event_per_tool_run(framework, kind, tmp_path):
    _, sender = run_lines(fixture_lines(framework, kind), tmp_path)
    events = sender.events()
    got = {e["toolId"]: (e.get("agent"), e["success"], e.get("errorMessage")) for e in events}
    assert len(events) == len(EXPECTED[framework]), [e["toolId"] for e in events]
    assert got == EXPECTED[framework]
    for e in events:
        assert_valid_event(e)
    assert len({e["transactionId"] for e in events}) == len(events)


def test_adk_merged_tools_placeholder_is_not_billed(tmp_path):
    lines = fixture_lines("adk", "raw")
    raw_ids = {
        sp["spanId"]
        for l in lines for rs in json.loads(l)["resourceSpans"] for ss in rs["scopeSpans"] for sp in ss["spans"]
        if {"key": "gen_ai.tool.name", "value": {"stringValue": "(merged tools)"}} in sp.get("attributes", [])
    }
    assert raw_ids  # the placeholder really is in ADK's output
    merged = [s for l in lines for s in iter_spans(json.loads(l)) if s.span_id in raw_ids]
    assert merged and not any(is_tool_run(s) for s in merged)
    _, sender = run_lines(lines, tmp_path)
    assert "(merged tools)" not in {e["toolId"] for e in sender.events()}


@pytest.mark.parametrize("framework", ["adk", "strands"])
def test_split_batch_kill_check(framework, tmp_path):
    """The fixtures really split runs across exports, and the bridge waits for the owner.

    For every tool span whose owning agent span is on a later line, no event
    may exist after the tool's own line, and the right one must exist at the end.
    """
    lines = fixture_lines(framework, "recipe")
    where = {}
    for i, l in enumerate(lines):
        for s in iter_spans(json.loads(l)):
            where[s.span_id] = (i, s)
    late = 0
    for i, s in where.values():
        if not is_tool_run(s):
            continue
        cur = s.parent_span_id
        while cur and where[cur][1].operation != "invoke_agent":
            cur = where[cur][1].parent_span_id
        if cur and where[cur][0] > i and "gen_ai.agent.name" not in s.attrs:
            late += 1
            _, sender = run_lines(lines[: i + 1], tmp_path / f"cut{i}")
            assert s.attrs["gen_ai.tool.name"] not in {e["toolId"] for e in sender.events()}
    if framework == "strands":
        assert late >= 3  # every Strands tool span is exported before its agent span
    _, sender = run_lines(lines, tmp_path / "full")
    assert {e["toolId"]: e.get("agent") for e in sender.events()} == {
        k: v[0] for k, v in EXPECTED[framework].items()
    }


@pytest.mark.parametrize("framework", ["adk", "strands"])
def test_raw_and_recipe_give_the_same_events(framework, tmp_path):
    _, a = run_lines(fixture_lines(framework, "raw"), tmp_path / "raw")
    _, b = run_lines(fixture_lines(framework, "recipe"), tmp_path / "recipe")
    assert sorted(a.events(), key=lambda e: e["transactionId"]) == sorted(b.events(), key=lambda e: e["transactionId"])
