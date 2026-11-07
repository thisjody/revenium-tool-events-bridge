"""The generator exercises attribution, and its ledger says what the bridge should send.

Before this, no invoke_agent span carried a job, organization or product and no tool span named its own agent, so a
bridge that sent the wrong agent, agenticJobId, organizationName or productName passed every soak (the class of
9a992ca). These tests drive the real generator.Gen with an offline fake tracer (soakfakes.py).
"""
import os
import re
import subprocess
import sys

import pytest

import soakfakes as F
from test_harness import load

sys.path.insert(0, os.path.join(F.REPO, "src"))
from revenium_tool_events.events import valid_job_id  # noqa: E402
from revenium_tool_events.otlp import _clean  # noqa: E402

SEED = 61107
N_TRACES = 600


@pytest.fixture
def gen_run(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    gen = F.load_generator(str(root / "tools" / "generator.py"), "gen_attr")
    ledger = tmp_path / "ledger.jsonl"
    tracer = F.run_generator(gen, str(ledger), SEED, N_TRACES, {"arng": gen.attribution_rng(SEED)})
    return gen, tracer, F.ledger_emits(str(ledger)), root


def _ops(tracer, op):
    return [s for s in tracer.all if s.attributes.get("gen_ai.operation.name") == op]


def test_every_top_level_agent_carries_a_valid_job_org_and_product(gen_run):
    gen, tracer, emits, root = gen_run
    top = [s for s in _ops(tracer, "invoke_agent") if s.parent is None]
    assert top
    spaced = 0
    for s in top:
        a = s.attributes
        assert valid_job_id(a.get(F.JOB)), a
        for k in (F.ORG, F.PROD):
            assert a.get(k) and _clean(k, a[k]) == a[k], (k, a)  # the bridge's reader keeps it as written
            spaced += " " in a[k]
        assert a[F.JOB].startswith("soak5t") and a[F.ORG].startswith("soak5t") and a[F.PROD].startswith("soak5t")
    assert spaced > 0  # names with a space are exercised


def test_sub_agents_carry_none_or_their_own(gen_run):
    gen, tracer, emits, root = gen_run
    subs = [s for s in _ops(tracer, "invoke_agent") if s.parent is not None]
    none = [s for s in subs if not any(k in s.attributes for k in (F.JOB, F.ORG, F.PROD))]
    own = [s for s in subs if any(k in s.attributes for k in (F.JOB, F.ORG, F.PROD))]
    assert none and own
    full = [s for s in own if all(k in s.attributes for k in (F.JOB, F.ORG, F.PROD))]
    some = [s for s in own if not all(k in s.attributes for k in (F.JOB, F.ORG, F.PROD))]
    assert full and some  # 'some of its own' is a strict subset
    assert 0.15 <= len(some) / len(subs) <= 0.45 and 0.15 <= len(full) / len(subs) <= 0.45
    for s in own:
        top = s
        while top.parent is not None:
            top = top.parent
        for k in (F.JOB, F.ORG, F.PROD):
            if k in s.attributes:
                assert s.attributes[k] != top.attributes.get(k)  # its own, so a wrong walk shows
                assert (valid_job_id(s.attributes[k]) if k == F.JOB else _clean(k, s.attributes[k]) == s.attributes[k])


def test_about_30_percent_of_tools_name_their_own_agent_including_late_and_flushed_parents(gen_run):
    gen, tracer, emits, root = gen_run
    tools = _ops(tracer, "execute_tool")
    own = [s for s in tools if "gen_ai.agent.name" in s.attributes]
    assert 0.22 <= len(own) / len(tools) <= 0.38, (len(own), len(tools))
    batch_of = {id(s): i for i, b in enumerate(tracer.batches) for s in b}
    before_agent = [s for s in own if F.nearest_agent(s) is not None
                    and batch_of[id(s)] < batch_of[id(F.nearest_agent(s))]]
    assert before_agent  # exported before the invoke_agent that holds its job (the 9a992ca case)
    by_sid = {e["span_id"]: e for e in emits}
    kinds = {by_sid[format(s.span_id, "016x")]["agent_ends"] for s in before_agent}
    assert {"late", "after_flush"} <= kinds, kinds
    for s in own:  # an own name that differs from its agent's, so taking the wrong one shows
        p = F.nearest_agent(s)
        if p is not None:
            assert s.attributes["gen_ai.agent.name"] != p.attributes["gen_ai.agent.name"]
        assert _clean("gen_ai.agent.name", s.attributes["gen_ai.agent.name"]) == s.attributes["gen_ai.agent.name"]


def test_the_ledger_records_the_documented_attribution_for_every_tool(gen_run):
    gen, tracer, emits, root = gen_run
    spans = {format(s.span_id, "016x"): s for s in _ops(tracer, "execute_tool")}
    assert len(emits) == len(spans)
    resource = gen.RESOURCE
    for e in emits:
        want = F.oracle(spans[e["span_id"]], resource)
        got = {k: e.get(k) for k in ("agent", "job_id", "organization", "product")}
        assert got == want, (e, want)
    # every shape is present: inherited from the top agent, from a sub-agent, none at all (orphans, bare sub-agents)
    assert any(e["job_id"] for e in emits) and any(e["job_id"] is None for e in emits)
    assert any(e["own_agent"] for e in emits) and any(not e["own_agent"] for e in emits)


def test_resource_fallback_is_part_of_the_ledger_rule(tmp_path, monkeypatch):
    sup, root = load(tmp_path, monkeypatch)
    gen = F.load_generator(str(root / "tools" / "generator.py"), "gen_attr_res")
    agent = F.FakeTracer().start_span("invoke_agent x", attributes={"gen_ai.operation.name": "invoke_agent",
                                                                    "gen_ai.agent.name": "x"})
    res = {"revenium.agent.name": "r_agent", F.JOB: "r-job", F.ORG: "R Org", F.PROD: "R Prod"}
    chain = [("invoke_agent", agent.attributes)]
    assert gen.expected_attribution({}, chain, res) == {"agent": "x", "job_id": "r-job", "organization": "R Org",
                                                        "product": "R Prod"}
    assert gen.expected_attribution({"gen_ai.agent.name": "own"}, [], res)["agent"] == "own"
    assert gen.expected_attribution({}, [], {}) == {"agent": None, "job_id": None, "organization": None,
                                                    "product": None}
    # the walk stops at the nearest invoke_agent: a grandparent agent's job is not taken
    chain = [("invoke_agent", {"gen_ai.agent.name": "sub"}), ("execute_tool", {}),
             ("invoke_agent", {"gen_ai.agent.name": "top", F.JOB: "top-job"})]
    assert gen.expected_attribution({}, chain, {})["job_id"] is None
    # but a span between the tool and its agent counts
    chain = [("execute_tool", {F.ORG: "Mid Org"}), ("invoke_agent", {"gen_ai.agent.name": "a", F.ORG: "A Org"})]
    assert gen.expected_attribution({}, chain, {})["organization"] == "Mid Org"


@pytest.mark.skipif(subprocess.run(["git", "-C", F.REPO, "cat-file", "-e", "354ec5e^{commit}"],
                                   capture_output=True).returncode != 0, reason="needs the repo history (354ec5e)")
def test_the_span_mix_is_unchanged_from_354ec5e_for_the_same_seed(tmp_path, monkeypatch):
    # Attribution draws from its own rng, so a seed still yields the traces it did before: earlier soaks stay comparable.
    sup, root = load(tmp_path, monkeypatch)
    old_src = subprocess.run(["git", "-C", F.REPO, "show", "354ec5e:verification/harness/tools/generator.py"],
                             capture_output=True, text=True, check=True).stdout.replace("@SOAK@", "soak5t")
    old_path = tmp_path / "old_generator.py"
    old_path.write_text(old_src)
    old = F.load_generator(str(old_path), "gen_old")
    F.run_generator(old, str(tmp_path / "old.jsonl"), SEED, N_TRACES)
    new = F.load_generator(str(root / "tools" / "generator.py"), "gen_new")
    F.run_generator(new, str(tmp_path / "new.jsonl"), SEED, N_TRACES, {"arng": new.attribution_rng(SEED)})
    keys = ("tool", "duration_ms", "success", "error_type", "nested", "orphan", "phase")
    a = [tuple(e[k] for k in keys) for e in F.ledger_emits(str(tmp_path / "old.jsonl"))]
    b = [tuple(e[k] for k in keys) for e in F.ledger_emits(str(tmp_path / "new.jsonl"))]
    assert len(a) > 500 and a == b
