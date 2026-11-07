"""What goes into each tool event: toolId, timestamp, duration, success, attribution, validation.

These tests, and the other test_gaps_* files, came out of a mutation-testing pass
(mutmut): each one fails on a change to the code that the rest of the suite let through.
"""

import json
import os
import time

import pytest

import spans as S
from conftest import RecordingSender
from helpers import A, B, C, T0, good_body, one_event, span_obj
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import build_event, invalid, off_allow_list, transaction_id
from revenium_tool_events.otlp import iter_spans


def test_tool_name_falls_back_to_the_span_name_when_the_attribute_is_missing(tmp_path):
    tool = S.span(B, A, "execute_tool lookup", {"gen_ai.operation.name": "execute_tool"})
    event = one_event([S.line(S.agent(A, ""), tool)], tmp_path)
    assert event["toolId"] == "lookup"


def test_the_tool_name_attribute_wins_over_the_span_name(tmp_path):
    tool = S.span(B, A, "execute_tool wrapper", {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup"})
    assert one_event([S.line(S.agent(A, ""), tool)], tmp_path)["toolId"] == "lookup"


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="no tzset")
@pytest.mark.parametrize("zone", ["<-08>8", "<+09>-9"])  # POSIX rules: no tz database needed
def test_timestamp_is_utc_whatever_the_host_timezone(zone):
    # Set explicitly: on a host already in UTC, local time and UTC agree and this would prove nothing.
    before = os.environ.get("TZ")
    os.environ["TZ"] = zone
    time.tzset()
    try:
        assert time.localtime(0).tm_hour != 0, f"{zone} is not set on this host"
        event = build_event(span_obj(end_ns=1_762_000_000_025_000_000), agent=None, job_id=None,
                            organization=None, product=None)
    finally:
        if before is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = before
        time.tzset()
    assert event["timestamp"] == "2025-11-01T12:26:40.025Z"


def test_a_zero_length_tool_span_is_still_billed(tmp_path):
    event = one_event([S.line(S.agent(A, ""), S.tool(B, A, "lookup", dur_ms=0))], tmp_path)
    assert event["durationMs"] == 0 and event["success"] is True


def test_a_sub_millisecond_tool_run_has_duration_zero():
    event = build_event(span_obj(end_ns=T0 + 400_000), agent=None, job_id=None, organization=None, product=None)
    assert event["durationMs"] == 0


def test_error_type_alone_marks_the_run_failed(tmp_path):
    tool = S.tool(B, A, "lookup", attrs={"error.type": "TimeoutError"})
    event = one_event([S.line(S.agent(A, ""), tool)], tmp_path)
    assert event["success"] is False and event["errorMessage"] == "TimeoutError"


def test_usage_metadata_carries_tool_type_agent_id_and_scope(tmp_path):
    tool = S.tool(B, A, "lookup", attrs={"gen_ai.tool.type": "function", "gen_ai.agent.id": "agent-7"})
    meta = one_event([S.line(S.agent(A, ""), tool)], tmp_path)["usageMetadata"]
    assert meta == {"spanId": B, "toolType": "function", "agentId": "agent-7", "instrumentationScope": "test.scope"}


def test_organization_and_product_are_inherited_from_the_agent_span(tmp_path):
    agent = S.agent(A, "", "planner", attrs={"revenium.organization.name": "Acme Co", "revenium.product.name": "Gold"})
    event = one_event([S.line(agent, S.tool(B, A, "lookup"))], tmp_path)
    assert event["organizationName"] == "Acme Co" and event["productName"] == "Gold"


def test_tool_span_attributes_win_over_the_agent_spans(tmp_path):
    agent = S.agent(A, "", "planner", attrs={"revenium.organization.name": "Parent", "revenium.product.name": "P",
                                             "revenium.job.id": "job-parent"})
    tool = S.tool(B, A, "lookup", attrs={"revenium.organization.name": "Acme", "revenium.product.name": "Gold",
                                         "revenium.job.id": "job-1"})
    event = one_event([S.line(agent, tool)], tmp_path)
    assert (event["organizationName"], event["productName"], event["agenticJobId"]) == ("Acme", "Gold", "job-1")


def test_resource_attributes_fill_what_no_span_names(tmp_path):
    res = {"service.name": "t", "revenium.agent.name": "svc agent", "revenium.job.id": "job-r",
           "revenium.organization.name": "Org R", "revenium.product.name": "Prod R"}
    agent = S.span(A, "", "invoke_agent x", {"gen_ai.operation.name": "invoke_agent"})  # an agent span with no name
    event = one_event([S.line(agent, S.tool(B, A, "lookup"), resource=res)], tmp_path)
    assert (event["agent"], event["agenticJobId"], event["organizationName"], event["productName"]) == \
        ("svc agent", "job-r", "Org R", "Prod R")


def test_revenium_agent_name_on_the_agent_span_is_used(tmp_path):
    agent = S.span(A, "", "invoke_agent x", {"gen_ai.operation.name": "invoke_agent", "revenium.agent.name": "Billing Bot"})
    assert one_event([S.line(agent, S.tool(B, A, "lookup"))], tmp_path)["agent"] == "Billing Bot"


def test_revenium_agent_name_on_the_tool_span_wins_after_waiting_for_its_ancestors(tmp_path):
    tool = S.tool(B, "f" * 16, "lookup", attrs={"revenium.agent.name": "Billing Bot"})
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(tool))
    now = [1000.0]
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, clock=lambda: now[0])
    bridge.process_file(str(src))           # its parent may still carry the job: it waits like any tool
    bridge.flush()
    assert sender.sends == []
    now[0] += Config().max_wait_seconds + 1
    bridge.tick(); bridge.flush()
    assert [e["agent"] for e in sender.events()] == ["Billing Bot"]


@pytest.mark.parametrize("where", ["attrs", "resource"])
def test_an_unattributed_tool_keeps_its_job_org_and_product(tmp_path, where):
    names = {"revenium.agent.name": "Bot A", "revenium.job.id": "job-9",
             "revenium.organization.name": "Org F", "revenium.product.name": "Prod F"}
    if where == "attrs":
        line = S.line(S.tool(B, "f" * 16, "lookup", attrs={k: v for k, v in names.items() if k != "revenium.agent.name"}),
                      resource={"service.name": "t", "revenium.agent.name": "Bot A"})
    else:
        line = S.line(S.tool(B, "f" * 16, "lookup"), resource={"service.name": "t", **names})
    src = tmp_path / "in.jsonl"
    src.write_bytes(line)
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src))
    assert sender.sends == [] and bridge.store.counts()["pending"] == 1
    bridge.drain()
    bridge.flush()
    (event,) = sender.events()
    assert (event["agent"], event["agenticJobId"], event["organizationName"], event["productName"]) == \
        ("Bot A", "job-9", "Org F", "Prod F")


def test_gen_ai_agent_name_on_the_tool_span_is_kept_when_unattributed(tmp_path):
    line = S.line(S.tool(B, "f" * 16, "lookup", attrs={"gen_ai.agent.name": "helper"}))
    # the explicit name releases it at once through _resolve; force the fallback path with drain on a fresh store
    span = next(iter_spans(json.loads(line)))
    assert Bridge(Store(str(tmp_path / "s.db")), None)._fallback(span)[0] == "helper"


def test_a_waiting_tool_does_not_hold_up_a_resolvable_one(tmp_path):
    first = S.line(S.tool(C, "e" * 16, "waits"))                 # parent e... never arrives
    second = S.line(S.tool(B, A, "lookup"))                       # parent A arrives next
    third = S.line(S.agent(A, "", "planner"))
    src = tmp_path / "in.jsonl"
    src.write_bytes(first + second + third)
    now = [1000.0]
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, clock=lambda: now[0])
    bridge.process_file(str(src))
    bridge.flush()
    assert [e["toolId"] for e in sender.events()] == ["lookup"]


def test_a_tool_is_released_exactly_when_its_wait_is_over(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_bytes(S.line(S.tool(B, "e" * 16, "lookup")))
    now = [1000.0]
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender, Config(max_wait_seconds=60), clock=lambda: now[0])
    bridge.process_file(str(src))
    now[0] += 60
    bridge.tick()
    bridge.flush()
    assert [e["toolId"] for e in sender.events()] == ["lookup"]


def test_a_malformed_timestamp_string_is_invalid():
    assert invalid(good_body(timestamp="2025-11-01 12:00:00")) is not None
    assert invalid(good_body()) is None


def test_a_non_canonical_uuid_transaction_id_is_invalid():
    tid = transaction_id(S.TRACE, B).upper()
    assert invalid(good_body(transactionId=tid)) is not None


@pytest.mark.parametrize("field,value", [("toolId", "look up"), ("traceId", "has space"),
                                         ("productName", "a b c d e")])
def test_free_text_in_an_identifier_or_name_field_is_off_the_allow_list(field, value):
    assert off_allow_list(good_body(**{field: value})) is not None
    assert off_allow_list(good_body()) is None
