"""Our events against Revenium's own Python SDK and its published spec.

Revenium's SDK (revenium-python-sdk) reports a tool call with
``report_tool_call``; here its real POST to /meter/v2/tool/events is caught
with respx. The bridge's events must use only fields the SDK itself sends,
with the same JSON types, and both must pass the strict published schema.
Skipped when the SDK isn't installed (pip install revenium-python-sdk respx).
"""

import json
import time

import pytest

from conftest import assert_valid_event, fixture_lines, run_lines

respx = pytest.importorskip("respx")
httpx = pytest.importorskip("httpx")
decorator = pytest.importorskip("revenium_middleware._metering.decorator")
context_mod = pytest.importorskip("revenium_middleware._metering.context")


@pytest.fixture()
def sdk_tool_event(monkeypatch):
    monkeypatch.delenv("REVENIUM_AGENTIC_JOB_ID", raising=False)
    monkeypatch.delenv("REVENIUM_CAPTURE_ERROR_MESSAGES", raising=False)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*/meter/v2/tool/events$").mock(
            return_value=httpx.Response(201, json={"id": "x", "label": "x", "resourceType": "tool-event", "signature": "s"})
        )
        decorator.configure(metering_url="http://metering.test", api_key="rev_mk_test")
        try:
            decorator.report_tool_call(
                tool_id="lookup",
                operation="execute",
                duration_ms=12,
                success=False,
                error_message="ValueError",
                usage_metadata={"spanId": "b7ad6b7169203331", "agentic_job_id": "job-1"},
                agent="planner",
                organization_name="org",
                product_name="prod",
                trace_id="0af7651916cd43dd8448eb211c80319c",
                transaction_id="0af7651916cd43dd8448eb211c80319c",
            )
            deadline = time.monotonic() + 6
            while not route.calls and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            decorator.configure()
        assert route.calls, "the SDK never posted its tool event"
        request = route.calls[0].request
        return request, json.loads(request.content)


def test_sdk_payload_passes_the_strict_published_schema(sdk_tool_event):
    _, body = sdk_tool_event
    assert_valid_event(body)  # checks the checker: the SDK's own event is valid


def test_sdk_sends_an_idempotency_key(sdk_tool_event):
    request, _ = sdk_tool_event
    assert request.headers.get("Idempotency-Key")
    assert request.headers.get("x-api-key") == "rev_mk_test"


@pytest.mark.parametrize("framework", ["adk", "strands"])
def test_bridge_events_use_only_sdk_fields_with_sdk_types(framework, sdk_tool_event, tmp_path):
    _, sdk = sdk_tool_event
    _, sender = run_lines(fixture_lines(framework, "recipe"), tmp_path)
    for event in sender.events():
        extra = set(event) - set(sdk)
        assert not extra, f"fields the SDK never sends: {extra}"
        for key, value in event.items():
            assert type(value) is type(sdk[key]), (key, value, sdk[key])
        assert_valid_event(event)
