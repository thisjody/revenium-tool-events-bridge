"""Regressions from the second blind review of 41627b4. Each test failed before its fix."""

import json
import sqlite3

import spans as S
from conftest import FakeRevenium, RecordingSender, http_sender, run_lines
from helpers import good_body
from revenium_tool_events import Bridge, Config, Store
from revenium_tool_events.events import transaction_id
from revenium_tool_events.sender import REJECTED, RETRY, SendResult

DAY = 86400.0
A, B, C = "a" * 16, "b" * 16, "c" * 16


# -- 1. a tool that names its own agent still takes job, org and product from its invoke_agent --------
def test_a_tool_that_names_its_agent_waits_for_the_job_on_its_invoke_agent(tmp_path):
    tool = S.line(S.tool(B, A, "lookup", attrs={"gen_ai.agent.name": "helper"}))
    agent = S.line(S.agent(A, "", "planner", attrs={
        "revenium.job.id": "job-42", "revenium.organization.name": "Org J", "revenium.product.name": "Prod J"}))
    src = tmp_path / "in.jsonl"
    src.write_bytes(tool)
    sender = RecordingSender()
    bridge = Bridge(Store(str(tmp_path / "s.db")), sender)
    bridge.process_file(str(src)); bridge.flush()
    assert sender.sends == []                      # its invoke_agent span is in a later export
    with open(src, "ab") as f:
        f.write(agent)
    bridge.process_file(str(src)); bridge.flush()
    (event,) = sender.events()
    assert (event["agent"], event["agenticJobId"], event["organizationName"], event["productName"]) == \
        ("helper", "job-42", "Org J", "Prod J")    # the span's own agent name stays authoritative
    _, replay = run_lines([tool, agent], tmp_path / "replay")
    assert replay.sends == sender.sends            # a replay on fresh state builds the same body
