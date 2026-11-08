"""Reading OTLP JSON: span ids, malformed entries, attribute kinds, the exception event."""

import base64
import json

import pytest

import spans as S
from conftest import run_lines
from helpers import A, B, C, one_event
from revenium_tool_events.otlp import iter_spans


def _req(*spans_, resource=None):
    return json.loads(S.line(*spans_, resource=resource))


def test_base64_span_ids_give_the_same_transaction_id_as_hex():
    sp = S.tool(B, "", "lookup")
    sp["traceId"] = base64.b64encode(bytes.fromhex(S.TRACE)).decode()
    sp["spanId"] = base64.b64encode(bytes.fromhex("0123456789abcdef")).decode()
    (span,) = list(iter_spans(_req(sp)))
    assert (span.trace_id, span.span_id) == (S.TRACE, "0123456789abcdef")


def test_a_wrong_length_hex_id_is_dropped():
    sp = S.tool("abc", "", "lookup")       # short hex span id, not valid base64 of 8 bytes
    assert list(iter_spans(_req(sp))) == []


def test_a_base64_id_of_the_wrong_length_is_dropped():
    sp = S.tool(B, "", "lookup")
    sp["traceId"] = base64.b64encode(b"\x01" * 8).decode()   # 8 bytes: a span id's length, not a trace id's
    assert list(iter_spans(_req(sp))) == []


def test_a_span_with_a_trace_id_but_no_span_id_is_dropped():
    sp = S.tool(B, "", "lookup")
    sp["spanId"] = ""
    assert list(iter_spans(_req(sp))) == []


def test_an_unparseable_start_time_is_never_sent_as_1970(tmp_path):
    sp = S.tool(B, A, "lookup")
    sp["startTimeUnixNano"] = "soon"
    _, sender = run_lines([S.line(S.agent(A, ""), sp)], tmp_path)
    assert sender.sends == []


@pytest.mark.parametrize("bad", ["resourceSpans", "scopeSpans", "spans"])
def test_one_malformed_entry_does_not_drop_the_rest_of_the_line(bad):
    req = _req(S.tool(B, "", "lookup"))
    if bad == "resourceSpans":
        req["resourceSpans"].insert(0, "junk")
    elif bad == "scopeSpans":
        req["resourceSpans"][0]["scopeSpans"].insert(0, "junk")
    else:
        req["resourceSpans"][0]["scopeSpans"][0]["spans"].insert(0, "junk")
    assert [s.span_id for s in iter_spans(req)] == [B]


def test_a_span_without_ids_does_not_drop_the_spans_after_it():
    bad = S.tool(C, "", "x")
    bad["traceId"] = ""
    req = _req(bad, S.tool(B, "", "lookup"))
    assert [s.span_id for s in iter_spans(req)] == [B]


def test_a_non_mapping_attribute_does_not_drop_the_attributes_after_it():
    sp = S.tool(B, "", "lookup")
    sp["attributes"].insert(0, "junk")
    (span,) = list(iter_spans(_req(sp)))
    assert span.attrs.get("gen_ai.tool.name") == "lookup"


@pytest.mark.parametrize("value,expect", [({"intValue": "42"}, "42"), ({"doubleValue": 7}, "7"),
                                          ({"boolValue": True}, "true"), ({"boolValue": False}, "false")])
def test_scalar_attribute_kinds_are_read(value, expect):
    sp = S.tool(B, "", "lookup")
    sp["attributes"].append({"key": "revenium.job.id", "value": value})
    (span,) = list(iter_spans(_req(sp)))
    assert span.attrs["revenium.job.id"] == expect


def test_the_exception_event_names_the_error_on_a_failed_span():
    sp = S.tool(B, "", "lookup", status=2, events=[
        {"name": "log", "attributes": [{"key": "exception.type", "value": {"stringValue": "Wrong"}}]},
        {"name": "exception", "attributes": [
            {"key": "exception.message", "value": {"stringValue": "secret"}},
            {"key": "exception.type", "value": {"stringValue": "ValueError"}}]}])
    (span,) = list(iter_spans(_req(sp)))
    assert span.attrs["error.type"] == "ValueError"


# -- status codes as enum names (protobuf->JSON converters write them) ------------
@pytest.mark.parametrize("code,expect", [
    ("STATUS_CODE_ERROR", 2), ("STATUS_CODE_OK", 1), ("STATUS_CODE_UNSET", 0),
    (2, 2), ("2", 2), (1, 1), (0, 0),
    ("status_code_error", 2), ("error", 2), ("ok", 1), ("", 0), (None, 0),
    ("ERROR_ISH", 2), (3, 2),                                         # unrecognised: read as ERROR, never success
])
def test_status_code_is_read_as_an_integer_or_an_enum_name(code, expect):
    sp = S.tool(B, "", "lookup", status=code)
    (span,) = list(iter_spans(_req(sp)))
    assert span.status_code == expect


def test_a_failed_span_with_an_enum_name_status_is_billed_as_a_failure(tmp_path):
    sp = S.tool(B, A, "lookup", status="STATUS_CODE_ERROR", events=[
        {"name": "exception", "attributes": [{"key": "exception.type", "value": {"stringValue": "TimeoutError"}}]}])
    event = one_event([S.line(S.agent(A, ""), sp)], tmp_path)
    assert event["success"] is False
    assert event["errorMessage"] == "TimeoutError"


def test_a_failed_span_with_an_enum_name_status_and_no_error_type_is_billed_as_a_failure(tmp_path):
    sp = S.tool(B, A, "lookup", status="STATUS_CODE_ERROR")
    event = one_event([S.line(S.agent(A, ""), sp)], tmp_path)
    assert event["success"] is False and event["errorMessage"] == "error"
