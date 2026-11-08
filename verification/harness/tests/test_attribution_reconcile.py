"""The reconcile checks attribution in the bridge's outbox bodies against the ledger (row m: a planted defect).

Revenium's read API returns no agent, agenticJobId or organization for tool events, so the check is on the bodies the
bridge built, against what the generator's ledger says the documented rule gives. The whole soak path runs offline:
the real generator (fake tracer) -> the collector recipe's keep-lists -> a bridge src/ tree in a subprocess -> the
real supervisor.reconcile(), with Revenium's line-item pull faked from the bodies the bridge sent.
"""
import json
import os
import shutil
import sqlite3

import pytest

import soakfakes as F
from test_harness import FakeLog, load

SEED = 61107
N_TRACES = 300
# The wait in the current Bridge._walk: at a missing ancestor, every span (one that names its agent too) waits unless its
# wait is over. 9a992ca introduced the wait for a span that names its agent; 2b65e4b rewrote that line to this form.
WAIT_BLOCK = ("            if row is None:\n"
              "                if waited:\n"
              "                    break\n"
              "                return _WAIT\n")
# The planted defect: a span that names its agent stops at the first missing ancestor instead of waiting (9a992ca reverted).
MUTANT_BLOCK = WAIT_BLOCK.replace("                if waited:\n", "                if explicit or waited:\n")


def _soak(tmp_path, monkeypatch, src):
    """One offline soak against the bridge tree at src; returns (supervisor, root)."""
    sup, root = load(tmp_path, monkeypatch)
    gen = F.load_generator(str(root / "tools" / "generator.py"), "gen_rec")
    tracer = F.run_generator(gen, str(root / "ledger.jsonl"), SEED, N_TRACES, {"arng": gen.attribution_rng(SEED)})
    (root / "otel").mkdir()
    lines = root / "otel" / "genai-traces.jsonl"
    lines.write_text("".join(F.collector_lines(tracer, str(root / "tools" / "collector.tmpl.yaml"), gen.RESOURCE)))
    F.run_bridge(src, str(lines), str(root / "state" / "state.db"), str(tmp_path))
    return sup, root


def _fake_revenium(sup, root, monkeypatch, product=lambda body: body.get("productName")):
    """Line items as Revenium returns them: toolId, transactionId, timestamp, product (no agent, job or org)."""
    db = sqlite3.connect(str(root / "state" / "state.db"))
    rows = []
    for tid, body in db.execute("SELECT transaction_id, body FROM outbox WHERE state='sent'"):
        b = json.loads(body)
        rows.append({"id": tid, "transactionId": tid, "toolId": b["toolId"], "timestamp": b["timestamp"],
                     "product": product(b)})
    db.close()
    monkeypatch.setattr(sup, "pull_line_items", lambda rk, sort=None: (rows, {"total_elements": len(rows),
                                                                              "unique_rows": len(rows)}))
    monkeypatch.setattr(sup, "http_get", lambda url, rk, bearer=False: (200, {}))
    return rows


def _reconcile(sup, root, monkeypatch, **kw):
    _fake_revenium(sup, root, monkeypatch, **kw)
    sup.DROPPED.clear()
    assert sup.reconcile(str(root), "rev_rk_x", FakeLog(), [0], [], {}, "") == 0
    return json.loads((root / "result.json").read_text())


def _mutant_src(tmp_path):
    """The repo's bridge with 9a992ca reverted: a tool span that names its own agent stops at the first missing
    ancestor instead of waiting for it, so it loses the job, organization and product of a later invoke_agent."""
    dst = tmp_path / "mutant_src"
    shutil.copytree(os.path.join(F.REPO, "src"), dst)
    p = dst / "revenium_tool_events" / "bridge.py"
    s = p.read_text()
    assert s.count(WAIT_BLOCK) == 1, "Bridge._walk's wait block moved; re-plant the defect against the current code"
    assert "explicit = " in s, "Bridge._walk no longer names the span's own agent `explicit`; re-plant the defect"
    m = s.replace(WAIT_BLOCK, MUTANT_BLOCK)
    assert m != s and m.count(MUTANT_BLOCK) == 1 and m.count(WAIT_BLOCK) == 0  # planted exactly once
    p.write_text(m)
    return str(dst)


def test_the_real_bridge_passes_with_attribution_checked(tmp_path, monkeypatch):
    sup, root = _soak(tmp_path, monkeypatch, os.path.join(F.REPO, "src"))
    r = _reconcile(sup, root, monkeypatch)
    assert r["bridge_body_mismatches"] == [], r["bridge_body_mismatches"][:5]
    assert r["verdict"] == "PASS"
    emits = F.ledger_emits(str(root / "ledger.jsonl"))
    assert r["billed_exactly_once"] == len(emits) > 300
    # the run really exercised it: bodies carry jobs, orgs, products, own agents, and some carry none
    db = sqlite3.connect(str(root / "state" / "state.db"))
    bodies = [json.loads(b) for (b,) in db.execute("SELECT body FROM outbox")]
    assert any("agenticJobId" in b for b in bodies) and any("agenticJobId" not in b for b in bodies)
    assert any(" " in b.get("organizationName", "") for b in bodies)
    assert any(b.get("agent", "").startswith("soak5t_adk") or b.get("agent", "").startswith("soak5t adk")
               for b in bodies)


def test_the_bridge_with_9a992ca_reverted_fails(tmp_path, monkeypatch):
    sup, root = _soak(tmp_path, monkeypatch, _mutant_src(tmp_path))
    r = _reconcile(sup, root, monkeypatch)
    assert r["verdict"] == "FAIL"
    bad = r["bridge_body_mismatches"]
    assert bad
    fields = {f for m in bad for f in m["fields"]}
    assert {"agenticJobId", "organizationName", "productName"} <= fields, fields
    assert "toolId" not in fields and "timestamp" not in fields  # it is attribution that differs, nothing else
    # Revenium's line items alone would not have caught it: every event is billed exactly once
    assert r["billed_exactly_once"] == r["ledger_tool_spans"]


@pytest.mark.parametrize("field,value", [("agenticJobId", "soak5t-job-999"), ("organizationName", "soak5t Wrong Org"),
                                         ("productName", "soak5t Wrong Product"), ("agent", "soak5t_wrong_agent")])
def test_one_mis_valued_attribution_field_fails(tmp_path, monkeypatch, field, value):
    sup, root = _soak(tmp_path, monkeypatch, os.path.join(F.REPO, "src"))
    db = sqlite3.connect(str(root / "state" / "state.db"))
    tid, body = db.execute("SELECT transaction_id, body FROM outbox ORDER BY transaction_id LIMIT 1").fetchone()
    b = json.loads(body)
    b[field] = value
    db.execute("UPDATE outbox SET body=? WHERE transaction_id=?", (json.dumps(b), tid))
    db.commit()
    db.close()
    r = _reconcile(sup, root, monkeypatch)
    assert r["verdict"] == "FAIL"
    assert [(m["tid"], m["fields"]) for m in r["bridge_body_mismatches"]] == [(tid, [field])]


def test_an_attribution_field_absent_from_the_ledger_must_be_absent_from_the_body(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    e = {"tool": "soak5t_lookup", "end_ns": 1_762_000_000_123_000_000, "duration_ms": 5, "success": True,
         "agent": "soak5t_planner", "job_id": None, "organization": None, "product": None, "own_agent": False}
    body = {"toolId": "soak5t_lookup", "timestamp": sup.iso(1_762_000_000_123), "durationMs": 5, "success": True,
            "agent": "soak5t_planner"}
    assert sup.body_mismatch_fields(body, e) == []
    assert sup.body_mismatch_fields(dict(body, agenticJobId="soak5t-job-001"), e) == ["agenticJobId"]
    assert sup.body_mismatch_fields({k: v for k, v in body.items() if k != "agent"}, e) == ["agent"]
    # a ledger from before attribution (no job/org/product keys) expects none in the body
    old = {k: v for k, v in e.items() if k not in ("job_id", "organization", "product", "own_agent")}
    assert sup.body_mismatch_fields(body, old) == []


def test_a_ledger_from_before_attribution_is_checked_on_the_old_four_fields_only(tmp_path, monkeypatch):
    # A recheck of a run made before attribution must not flip its verdict: that generator never recorded what the
    # bridge should send (its "agent" was only the invoke_agent's name), so only toolId/timestamp/durationMs/success.
    sup, root = load(tmp_path, monkeypatch)
    old = {"tool": "soak5t_lookup", "end_ns": 1_762_000_000_123_000_000, "duration_ms": 5, "success": True,
           "agent": "soak5t_planner"}
    body = {"toolId": "soak5t_lookup", "timestamp": sup.iso(1_762_000_000_123), "durationMs": 5, "success": True}
    assert sup.body_mismatch_fields(body, old) == []
    assert sup.body_mismatch_fields(dict(body, productName="x", agent="y"), old) == []
    assert sup.body_mismatch_fields(dict(body, success=False), old) == ["success"]


def test_a_span_the_bridge_logged_as_wait_expired_is_listed_not_failed_on_attribution(tmp_path, monkeypatch):
    # README: a tool span whose ancestor never arrives in time is sent with what is known. A kill or outage can run
    # a late agent's wait out while the bridge is down, so that span's attribution can't follow the full-chain rule.
    # It is listed (with sent and expected) instead of failing the run; every other field is still checked.
    sup, root = _soak(tmp_path, monkeypatch, os.path.join(F.REPO, "src"))
    emits = {e["span_id"]: e for e in F.ledger_emits(str(root / "ledger.jsonl"))}
    sid = next(s for s, e in sorted(emits.items()) if e["job_id"])
    tid = str(sup.uuid.uuid5(sup.NS, f"{emits[sid]['trace_id']}:{sid}"))
    db = sqlite3.connect(str(root / "state" / "state.db"))
    b = json.loads(db.execute("SELECT body FROM outbox WHERE transaction_id=?", (tid,)).fetchone()[0])
    for k in ("agenticJobId", "organizationName", "productName"):
        b.pop(k, None)
    db.execute("UPDATE outbox SET body=? WHERE transaction_id=?", (json.dumps(b), tid))
    db.commit()
    db.close()
    (root / "logs").mkdir(exist_ok=True)
    (root / "logs" / "bridge.log").write_text(
        f"2026-11-07 10:00:00,000 INFO tool span {sid}: an ancestor span never arrived; sending with what is known\n")
    r = _reconcile(sup, root, monkeypatch)
    assert r["verdict"] == "PASS", r["bridge_body_mismatches"]
    assert [x["tid"] for x in r["attribution_wait_expired"]] == [tid]
    assert r["bodies_checked"] == r["ledger_tool_spans"]
    # the exemption is attribution only
    db = sqlite3.connect(str(root / "state" / "state.db"))
    db.execute("UPDATE outbox SET body=? WHERE transaction_id=?", (json.dumps(dict(b, success=not b["success"])), tid))
    db.commit()
    db.close()
    r = _reconcile(sup, root, monkeypatch)
    assert r["verdict"] == "FAIL" and [m["fields"] for m in r["bridge_body_mismatches"]] == [["success"]]


def test_live_product_is_recorded_per_row_and_never_gates(tmp_path, monkeypatch):
    sup, root = _soak(tmp_path, monkeypatch, os.path.join(F.REPO, "src"))
    r = _reconcile(sup, root, monkeypatch, product=lambda body: None)  # Revenium returns no product at all
    assert r["verdict"] == "PASS"
    lp = r["live_product"]
    assert len(lp["rows"]) == r["billed_exactly_once"]
    assert all(set(x) == {"tid", "live", "sent"} for x in lp["rows"])
    assert lp["equal_to_sent"] == sum(1 for x in lp["rows"] if x["sent"] is None)
    md = (root / "RESULT.md").read_text()
    assert "agent/agenticJobId/organizationName/productName" in md and "information only" in md
