"""Regressions from the second blind review of 41627b4 that still apply. Each test failed before its fix."""

import spans as S
from conftest import RecordingSender, run_lines
from revenium_tool_events import Bridge, Store

A, B = "a" * 16, "b" * 16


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


# -- 5. a free-text error.type still marks the run failed, and its text is never sent ----------------
def test_a_free_text_error_type_marks_the_run_failed_without_sending_its_text(tmp_path):
    lines = [S.line(S.agent(A, ""), S.tool(B, A, "lookup", attrs={"error.type": "Read timed out"}))]  # status UNSET
    _, sender = run_lines(lines, tmp_path)
    (event,) = sender.events()
    assert event["success"] is False and event["errorMessage"] == "error"
    assert "Read timed out" not in sender.sends[0][1]
    state = b"".join(p.read_bytes() for p in tmp_path.glob("state.db*"))
    assert b"Read timed out" not in state
