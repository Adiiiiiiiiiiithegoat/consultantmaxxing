"""Offline tests for the single agent (consultant/agent.py): the loop and each action, the
write-up with citations, validator + repair, deliverables, the partner flag, real mode,
caps, kill-and-resume and the eval runner. Fictional bakery case, scripted LLM."""

import pytest

from consultant import agent as agent_mod
from consultant.agent import Agent, system_prompt
from consultant.agents.research_associate import Brief, ResearchResult
from consultant.evals.simulator import Interviewer
from consultant.llm import QuotaExhausted
from consultant.research.fact_store import Fact
from consultant.workspace import Workspace
from tests.test_engagement import ScriptedLLM
from tests.test_simulator import BAKERY

URL = "https://example.org/pune-bakeries-2025"


class AgentLLM(ScriptedLLM):
    """Scripted agent turns; the write-up cites the client fact, the analysis and the
    estimate, plus one number (37) that is in no evidence: the repair pass must remove it."""

    def __init__(self, turns, die_at: int | None = None, **kw):
        super().__init__(**kw)
        self.turns, self.prompts, self.story_inputs, self.matched = list(turns), [], [], []
        self.die_at = die_at

    def structured(self, role, msgs, schema):
        if schema.__name__ == "AgentTurn":
            if self.forbid:
                raise AssertionError("unexpected agent turn on resume")
            if self.die_at is not None and len(self.prompts) == self.die_at:
                raise QuotaExhausted("scripted kill")
            self.prompts.append(msgs)
            assert role == "agent"
            return schema(**self.turns.pop(0))
        if schema.__name__ == "Match":
            self.matched.append(msgs[-1]["content"])
        return super().structured(role, msgs, schema)

    def StoryDraft(self, user):
        self.story_inputs.append(user)
        return {"answer": "Raise cake prices about 10% and contract butter supply.",
                "arguments": [{"title": "Profits fell because costs rose while prices froze",
                               "text": "Profits fell 20% and costs grew 15.8%.",
                               "refs": ["F1", "A1"]},
                              {"title": "A price rise in line with rivals restores margin",
                               "text": "A 10% rise is feasible; margins would recover 37%.",
                               "refs": ["S1"]}],
                "risks": ["Volume loss if rivals hold prices"],
                "next_steps": ["Negotiate butter contracts"], "open_questions": [],
                "confidence": "medium",
                "confidence_reason": "client data and one analysis agree",
                "key_evidence": ["F1", "A1"], "would_change": ["butter prices fall back"],
                "slides": [{"action_title": "Costs rose 15.8% while prices stayed frozen",
                            "points": ["profits fell 20%"], "refs": ["F1", "A1"]}]}

    def Fixes(self, user):
        return {"fixes": []}  # no usable fix: flagged numbers are removed


class FakeRA:
    """Stores what a research associate stores: each fact with its URL and verbatim quote."""
    questions: list[str] = []
    backends: list[str] = []
    web_tokens = 0  # what each research question spends on Claude's web calls

    def __init__(self, llm, web, store, eid, caps=None, **k):
        self.store, self.eid = store, eid
        FakeRA.allow_estimate = k.get("allow_estimate", True)
        FakeRA.backends.append(k.get("backend", "ddg"))
        FakeRA.as_of = k.get("as_of")

    def research(self, question, hypothesis_id=None, context=""):
        FakeRA.questions.append(question)
        quote = "Pune has about 1,400 bakeries."
        f = Fact(engagement_id=self.eid, claim="Pune has about 1,400 bakeries", value=1400,
                 unit="bakeries", period="2025", source_url=URL, source_title="Pune survey",
                 quote=quote, source_type="press", credibility=4)
        f.id = self.store.add(f)
        brief = Brief(answer=f"About 1,400 [F{f.id}].", value=1400, unit="bakeries",
                      period="2025", fact_ids=[f.id], confidence="medium", gaps="")
        return ResearchResult(question, brief, [f], [], spent={"tokens": 100, "searches": 2,
                                                              "web_tokens": FakeRA.web_tokens})


@pytest.fixture
def fake_research(monkeypatch):
    FakeRA.questions, FakeRA.backends, FakeRA.web_tokens = [], [], 0
    verified = []
    monkeypatch.setattr(agent_mod, "ResearchAssociate", FakeRA)
    monkeypatch.setattr(agent_mod, "verify_facts",
                        lambda store, web, eid, llm: verified.append(eid) or {"ok": 1})
    return verified


CASE_TURNS = [
    {"action": "ask", "content": "How big is the profit decline and the timeline?"},
    {"action": "analyse",
     "content": "# cost growth and the price rise we assume\n"
                "RESULT = {'cost_growth_pct': round((22 - 19) / 19 * 100, 1), "
                "'price_rise_pct': ASSUMPTIONS['S1']}",
     "assumptions": [{"name": "feasible cake price rise", "value": 10, "unit": "%",
                      "rationale": "rivals raised cake prices 12%"}]},
    {"action": "research", "content": "How many bakeries are there in Pune in 2025?"},
    {"action": "finish", "content": "Raise cake prices 10% and contract butter: costs grew "
                                    "15.8% while prices froze."},
]


WEB = object()  # research is faked; the agent only checks that a web is there


def case_agent(tmp_path, llm, profile="agent", eid="a1", web=WEB):
    ws = Workspace.open(eid, root=tmp_path, mode="case", profile=profile)
    iv = Interviewer(BAKERY, llm)
    iv.log = ws.state.notes.get("interview_log", [])
    return Agent(llm, ws, interviewer=iv, web=web), ws, iv


def test_case_mode_loop_actions_citations_and_deliverables(tmp_path, fake_research):
    llm = AgentLLM(CASE_TURNS)
    ag, ws, iv = case_agent(tmp_path, llm)
    out = ag.run()
    st, eid = ws.state, "a1"
    system = llm.prompts[0][0]["content"]
    assert all(f"'{a}'" in system for a in ("ask", "analyse", "research", "finish"))
    assert "Playbook: profitability" in system and "break_even_units" in system
    # ask: the reply is a verified client fact, shown to the agent with its id
    f1 = ws.facts.get(1)
    assert f1.source_type == "client" and f1.verified and f1.quote.startswith("Profits fell 20%")
    assert "INTERVIEWER [F1]: Profits fell 20%" in llm.prompts[1][1]["content"]
    # analyse: the estimate is registered first (S1) and readable in the script; A1 holds RESULT
    a = ws.facts.assumptions(eid)
    assert [(x.id, x.name, x.value) for x in a] == [(1, "feasible cake price rise", 10)]
    assert st.analyses[0].ok and st.analyses[0].result == {"cost_growth_pct": 15.8,
                                                           "price_rise_pct": 10}
    assert st.analyses[0].purpose == "cost growth and the price rise we assume"
    assert "ANALYSIS [S1]" in llm.prompts[2][1]["content"]
    assert 'RESULT [A1]: {"cost_growth_pct": 15.8' in llm.prompts[2][1]["content"]
    assert not any("RESULT" in m for m in llm.matched)          # interviewer never sees code
    # research: facts stored with URL + quote, ids back to the agent
    f2 = ws.facts.get(2)
    assert f2.source_url == URL and f2.quote and "FINDINGS [F2]" in llm.prompts[3][1]["content"]
    assert FakeRA.questions == ["How many bakeries are there in Pune in 2025?"]
    assert FakeRA.allow_estimate is False      # case mode: no model-guessed estimates
    assert fake_research == [eid]                               # web facts get verified
    # the write-up: same agent, its final answer, the whole work log and the evidence ids
    (brief,) = llm.story_inputs
    assert "YOUR FINAL ANSWER:\nRaise cake prices 10%" in brief
    assert "INTERVIEWER [F1]" in brief and "EVIDENCE:" in brief and "S1: feasible" in brief
    # validator + repair: the unsourced 37 is removed, the sourced numbers stay
    assert st.notes["unverified_removed"] == ["37 in argument 2 (not in the evidence it cites)"]
    d = out["draft"]
    assert "[unverified figure]" in d.arguments[1].text and "15.8%" in d.arguments[0].text
    assert st.steps_done == ["verify", "story0", "repair", "deliver"]   # partner off
    assert llm.reviews == 0 and len(iv.log) == 1
    files = {p.name for p in (ws.dir / "deliverables").iterdir()}
    assert {"memo.md", "storyline.md", "storyline.json", "model.xlsx", "sources.md",
            "assumptions.md", "validation.json"} <= files
    assert URL in (ws.dir / "deliverables" / "sources.md").read_text(encoding="utf-8")
    assert "feasible cake price rise" in (ws.dir / "deliverables" / "assumptions.md"
                                          ).read_text(encoding="utf-8")
    assert out["final"].startswith("Raise cake prices") and not out["stopped"]


def test_partner_flag_reviews_once_revises_once_and_ships_the_better_draft(tmp_path,
                                                                          fake_research):
    llm = AgentLLM(CASE_TURNS)
    ag, ws, _ = case_agent(tmp_path, llm, profile="agent-partner")
    ag.run()
    st = ws.state
    # ScriptedLLM's partner blocks the first draft and approves the revision
    assert st.steps_done == ["verify", "story0", "review0", "story1", "review1", "repair",
                             "deliver"]
    assert llm.reviews == 2 and st.notes["shipped_draft"] == "story1"
    assert "PARTNER REVIEW" in llm.story_inputs[1] and "YOUR PREVIOUS DRAFT" in llm.story_inputs[1]


def test_real_mode_has_no_interviewer_and_researches(tmp_path, fake_research):
    llm = AgentLLM([{"action": "ask", "content": "What are your margins?"},
                    {"action": "research", "content": "How many bakeries are there in Pune?"},
                    {"action": "finish", "content": "Enter Pune."}])
    ws = Workspace.create("r1", root=tmp_path, mode="real", profile="agent-real",
                          problem_statement="Should a bakery chain enter Pune?")
    out = Agent(llm, ws, web=object()).run()
    system = llm.prompts[0][0]["content"]
    assert "'ask'" not in system and "no interviewer" in system
    assert "CLIENT: Should a bakery chain enter Pune?" in llm.prompts[0][1]["content"]
    assert "Questions left" not in llm.prompts[0][1]["content"]
    assert "there is no interviewer" in llm.prompts[1][1]["content"]   # ask refused, loop goes on
    assert "Research questions left: 10" in llm.prompts[0][1]["content"]   # agent-real caps
    assert FakeRA.questions and out["deliverables"]["memo"] == "deliverables/memo.md"
    assert FakeRA.allow_estimate is True
    assert system_prompt("case") != system_prompt("real")


def test_out_of_actions_the_next_turn_is_the_answer(tmp_path, monkeypatch):
    prof = agent_mod.load_profile("agent") | {"max_questions": 1, "max_analyses": 0,
                                              "max_research": 0}
    monkeypatch.setattr(agent_mod, "load_profile", lambda name: prof)
    llm = AgentLLM([{"action": "ask", "content": "How big is the profit decline?"},
                    {"action": "ask", "content": "Raise cake prices."}])
    ag, ws, _ = case_agent(tmp_path, llm, web=None)
    out = ag.run()
    assert "Give your final answer now (action=finish)" in llm.prompts[1][1]["content"]
    assert out["final"] == "Raise cake prices." and len(llm.prompts) == 2


def test_killed_mid_loop_resumes_without_repeating_actions(tmp_path, fake_research):
    llm = AgentLLM(CASE_TURNS, die_at=2)
    ag, ws, iv = case_agent(tmp_path, llm)
    with pytest.raises(QuotaExhausted):
        ag.run()
    assert [e["role"] for e in ws.state.notes["agent_log"]] == [
        "interviewer", "candidate", "interviewer", "analysis", "result"]
    llm2 = AgentLLM(CASE_TURNS[2:])
    ag2, ws2, iv2 = case_agent(tmp_path, llm2)
    ag2.run()
    assert len(llm2.prompts) == 2 and len(iv2.log) == 1               # nothing asked twice
    assert len(ws2.state.analyses) == 1 and len(ws2.facts.facts("a1")) == 2
    assert "RESULT [A1]" in llm2.prompts[0][1]["content"]             # earlier work still seen
    # a finished engagement makes no calls on resume
    ag3, _, _ = case_agent(tmp_path, AgentLLM([], forbid_calls=True))
    assert ag3.run()["draft"].answer.startswith("Raise cake prices")


def test_eval_runner_runs_the_agent_by_default(tmp_path):
    from consultant.evals import run_system
    from consultant.evals.judge import OUTCOME, PROCESS

    class Judged(AgentLLM):
        def ProcessVerdict(self, user):
            assert "ANALYSIS" in user and "RESULT [A1]" in user          # the work record
            return {k: {"justification": "ok", "score": 4} for k in PROCESS}

        def OutcomeVerdict(self, user):
            answer = user.split("CANDIDATE FINAL ANSWER")[1]
            assert "**Recommendation:** Raise cake prices" in answer
            return {k: {"justification": "ok", "score": 4} for k in OUTCOME}
    turns = [t for t in CASE_TURNS if t["action"] != "research"]   # no web in this runner
    row = run_system.run_case(Judged(turns), BAKERY, tmp_path)
    sub = row["submission"]
    assert [t["role"] for t in sub["transcript"]] == ["interviewer", "candidate", "interviewer"]
    assert sub["questions_asked"] == 1 and "S1" not in sub["final_answer"]
    assert all(row["scores"][k] == 4 for k in PROCESS + OUTCOME)


def test_web_token_cap_switches_the_rest_of_the_engagement_to_duckduckgo(tmp_path,
                                                                           fake_research):
    from consultant.tracing import Tracer
    FakeRA.web_tokens = 250_000  # agent-real's cap is 400K: the third question goes to ddg
    turns = [{"action": "research", "content": f"Question {i}?"} for i in range(4)]
    llm = AgentLLM(turns + [{"action": "finish", "content": "Enter Pune."}])
    llm.tracer = Tracer(root=tmp_path / "traces")
    ws = Workspace.create("w1", root=tmp_path, mode="real", profile="agent-real",
                          problem_statement="Should a bakery chain enter Pune?")
    Agent(llm, ws, web=object()).investigate()
    assert FakeRA.backends == ["claude", "claude", "ddg", "ddg"]
    assert ws.state.notes["web_tokens"] == 1_000_000 and ws.state.notes["web_cap_hit"]
    assert [d.decision for d in ws.state.decisions].count(
        "web token cap reached: DuckDuckGo from here") == 1          # logged once
    assert [e["cap"] for e in llm.tracer.events("web_cap_reached")] == [400_000]
    # the count is kept in the workspace, so a resumed engagement stays on ddg
    FakeRA.backends = []
    ws2 = Workspace.open("w1", root=tmp_path)
    ws2.state.notes.pop("agent_final")
    llm2 = AgentLLM([{"action": "research", "content": "Question 5?"},
                     {"action": "finish", "content": "Enter Pune."}])
    llm2.tracer = llm.tracer
    Agent(llm2, ws2, web=object()).investigate()
    assert FakeRA.backends == ["ddg"]


# ---- insight variants (profiles agent-v1..v4) ------------------------------------------
class VariantLLM(AgentLLM):
    """AgentLLM plus the plain baseline's turns (one queue across samples), the selector and
    the so-what check. Records the cache flag of each baseline turn."""

    def __init__(self, turns, base=(), best=1, **kw):
        super().__init__(turns, **kw)
        self.base, self.best, self.caches, self.so_what_msgs = list(base), best, [], []

    def structured(self, role, msgs, schema, **kw):
        name = schema.__name__
        if name in ("Turn", "Pick", "SoWhat") and self.forbid:
            raise AssertionError(f"unexpected {name} on resume")
        if name == "Turn":
            assert role == "baseline"
            self.caches.append(kw.get("cache", True))
            return schema(**self.base.pop(0))
        if name == "Pick":
            assert role == "agent" and "ANSWER 3:" in msgs[-1]["content"]
            return schema(reason="the sharpest insight", best=self.best)
        if name == "SoWhat":
            self.so_what_msgs.append(msgs)
            return schema(driver="butter prices", missing="supplier options",
                          actionable=False, fix="name the supplier contract")
        return super().structured(role, msgs, schema)


def test_v1_plain_first_answer_then_the_agent_verifies_it(tmp_path, fake_research):
    base = [{"action": "ask", "content": "How big is the profit decline and the timeline?"},
            {"action": "final_answer", "content": "Raise prices: profits fell 20%."}]
    llm = VariantLLM(CASE_TURNS, base=base)
    ag, ws, iv = case_agent(tmp_path, llm, profile="agent-v1")
    out = ag.run()
    st = ws.state
    assert agent_mod.VERIFY in llm.prompts[0][0]["content"]
    first = llm.prompts[0][1]["content"]
    assert "INTERVIEWER [F1]: Profits fell 20%" in first        # the plain interview, as facts
    assert "FIRST_ANSWER: Raise prices: profits fell 20%." in first
    assert "Questions left: 4." in first                         # verify's own question cap
    assert llm.caches == [True, True]                            # V1 may reuse plain's cache
    assert st.notes["seeded_questions"] == 1 and st.steps_done[0] == "first0"
    assert len(iv.log) == 2 and len(ws.facts.facts("a1")) == 2   # both phases; F1 not doubled
    assert out["final"].startswith("Raise cake prices") and "repair" in st.steps_done
    ag2, _, _ = case_agent(tmp_path, VariantLLM([], forbid_calls=True), profile="agent-v1")
    assert ag2.run()["draft"].answer.startswith("Raise cake prices")   # resumes, no calls


def test_v3_best_of_three_independent_first_answers(tmp_path, fake_research):
    base = [{"action": "final_answer", "content": f"Answer {k}."} for k in (1, 2, 3)]
    llm = VariantLLM(CASE_TURNS, base=base, best=2)
    ag, ws, _ = case_agent(tmp_path, llm, profile="agent-v3")
    ag.run()
    assert llm.caches == [True, False, False]                    # samples 2 and 3 are fresh
    assert "FIRST_ANSWER: Answer 2." in llm.prompts[0][1]["content"]
    assert "Answer 1." not in llm.prompts[0][1]["content"]
    assert ws.state.notes["first_answer"] == 1
    assert "first answer 2 of 3 chosen" in [d.decision for d in ws.state.decisions]


def test_v2_drops_the_playbooks_and_keeps_the_tools(tmp_path, fake_research):
    llm = AgentLLM(CASE_TURNS)
    ag, _, _ = case_agent(tmp_path, llm, profile="agent-v2")
    ag.run()
    system = llm.prompts[0][0]["content"]
    assert "PLAYBOOKS" not in system and "Playbook: profitability" not in system
    assert "break_even_units" in system and all(f"'{a}'" in system
                                                for a in ("ask", "analyse", "research"))
    assert "Playbook: profitability" in system_prompt("case")    # the default keeps them


def test_v4_so_what_check_once_before_finishing(tmp_path, fake_research):
    turns = [{"action": "finish", "content": "Raise cake prices."},
             {"action": "finish", "content": "Raise cake prices 10% and sign a butter contract."}]
    llm = VariantLLM(turns)
    ag, ws, _ = case_agent(tmp_path, llm, profile="agent-v4")
    out = ag.run()
    assert len(llm.so_what_msgs) == 1 and agent_mod.SO_WHAT in llm.so_what_msgs[0][1]["content"]
    second = llm.prompts[1][1]["content"]
    assert "DRAFT_ANSWER: Raise cake prices." in second
    assert "Specific enough to act on Monday: no" in second and "supplier contract" in second
    assert out["final"] == "Raise cake prices 10% and sign a butter contract."
    plain = AgentLLM([turns[0]])
    case_agent(tmp_path, plain, eid="a2")[0].run()               # default: no check
    assert len(plain.prompts) == 1


def test_variants_table_has_one_column_per_run(tmp_path, monkeypatch):
    import json

    from consultant.evals import baseline, variants
    from consultant.evals.judge import RUBRIC
    monkeypatch.setattr(baseline, "RESULTS", tmp_path)
    for name, score in (("agent-dev", 3), ("opus-dev", 4)):
        (tmp_path / name).mkdir()
        for c in ("c1", "c2"):
            (tmp_path / name / f"{c}.json").write_text(json.dumps(
                {"scores": dict.fromkeys(RUBRIC, score), "overall": score}))
    t = variants.table(["agent-dev", "opus-dev", "v1-dev"])
    assert "| | agent | plain Opus | V1 think+verify |" in t
    assert "| overall | 3.00 | 4.00 | – |" in t and "| cases | 2 | 2 | 0 |" in t
    assert all(n in [r for r, _ in variants.RUNS] for n in ("agent-dev", "v4-dev"))
    assert variants.SPLIT == "dev"                               # never the confirmation set


def test_agent_clean_profile_loads_the_clean_playbooks(tmp_path, fake_research):
    from consultant.knowledge import playbooks
    llm = AgentLLM(CASE_TURNS)
    ag, _, _ = case_agent(tmp_path, llm, profile="agent-clean")
    ag.run()
    system = llm.prompts[0][0]["content"]
    assert playbooks.load("pricing", playbooks.CLEAN) in system
    assert playbooks.load("pricing") not in system
    assert playbooks.load("pricing") in system_prompt("case")    # the default is unchanged


def _results(root, name, scores, cases):
    import json

    from consultant.evals.judge import RUBRIC
    (root / name).mkdir()
    for c, s in zip(cases, scores, strict=True):
        (root / name / f"{c}.json").write_text(json.dumps(
            {"scores": dict.fromkeys(RUBRIC, s), "overall": s}))


def test_confirm_table_pools_sets_and_counts_case_wins(tmp_path, monkeypatch):
    import pytest

    from consultant.evals import baseline, confirm
    monkeypatch.setattr(baseline, "RESULTS", tmp_path)
    cases = ["c1", "c2", "c3"]
    _results(tmp_path, "a", [4, 3, 2], cases)
    _results(tmp_path, "o", [3, 3, 4], cases)
    _results(tmp_path, "a2", [5], ["c4"])
    _results(tmp_path, "o2", [1], ["c4"])
    t = confirm.table("One", 3, [("a", "o")], ("x", "y"))
    assert "| | x | y | x wins | y wins | ties |" in t
    assert "| overall | 3.00 | 3.33 | 1 | 1 | 1 |" in t
    assert "| key_insight | 3.00 | 3.33 | 1 | 1 | 1 |" in t
    pool = confirm.table("Pool", 4, [("a", "o"), ("a2", "o2")], ("x", "y"))
    assert "| overall | 3.50 | 2.75 | 2 | 1 | 1 |" in pool
    with pytest.raises(SystemExit, match="expected 5 cases"):      # never a partial table
        confirm.table("Short", 5, [("a", "o")], ("x", "y"))
    (tmp_path / "o" / "c3.json").unlink()
    with pytest.raises(SystemExit, match="different cases"):       # paired cases only
        confirm.table("Unpaired", 3, [("a", "o")], ("x", "y"))


def _confirm_env(tmp_path, monkeypatch):
    import json
    import types

    from consultant.evals import baseline, confirm
    ids = {"dev": [f"d{i}" for i in range(15)], "confirm": [f"k{i}" for i in range(10)]}
    monkeypatch.setattr(baseline, "RESULTS", tmp_path)
    monkeypatch.setattr(confirm, "CASES", tmp_path)
    monkeypatch.setattr(confirm, "load_cases", lambda s: [types.SimpleNamespace(id=i)
                                                          for i in ids[s]])
    monkeypatch.setattr(confirm, "models_config", lambda: {"roles": dict.fromkeys(
        ("agent", "baseline", "judge"), {"model": "claude_cli/opus"})})
    (tmp_path / "dev_split.json").write_text(json.dumps(ids))
    return ids


def test_confirm_runs_agent_clean_on_25_and_plain_opus_on_10(tmp_path, monkeypatch, capsys):
    import pytest

    from consultant.evals import baseline, confirm, run_system
    ids = _confirm_env(tmp_path, monkeypatch)
    test_ids = [f"t{i}" for i in range(15)]
    _results(tmp_path, "agent-dev", [4] * 15, ids["dev"])
    _results(tmp_path, "opus-dev", [3] * 15, ids["dev"])
    _results(tmp_path, "agent-test", [3] * 15, test_ids)
    _results(tmp_path, "baseline-opus-test", [3] * 15, test_ids)
    calls = []

    def system(split, n, name, prof):
        calls.append((split, n, name, prof))
        if not (tmp_path / name).exists():
            _results(tmp_path, name, [2] * len(ids[split]), ids[split])
        return {"done": len(ids[split]), "total": len(ids[split])}

    def stopped(split, name):
        calls.append((split, name))
        return {"cases_done": 3, "cases_total": 10}             # a stop: no tables, rerun

    monkeypatch.setattr(run_system, "run_cases", system)
    monkeypatch.setattr(baseline, "run", stopped)
    with pytest.raises(SystemExit, match="rerun the same command"):
        confirm.main()
    assert calls == [("dev", None, "agent-clean-dev", "agent-clean"), ("confirm", "opus-confirm")]
    assert "###" not in capsys.readouterr().out

    def finished(split, name):
        _results(tmp_path, name, [4] * 10, ids[split])
        return {"cases_done": 10, "cases_total": 10}

    monkeypatch.setattr(baseline, "run", finished)
    calls.clear()
    confirm.main()
    assert calls == [("dev", None, "agent-clean-dev", "agent-clean"),
                     ("confirm", None, "agent-clean-confirm", "agent-clean")]
    out = capsys.readouterr().out
    assert out.count("###") == 5 and "upper bound" in out
    dev, conf, pool, held, leak = out.split("### ")[1:]
    assert dev.startswith("Development 15: agent-clean vs plain Opus")
    assert "| overall | 2.00 | 3.00 | 0 | 15 | 0 |" in dev
    assert "| overall | 2.00 | 4.00 | 0 | 10 | 0 |" in conf
    assert "| overall | 2.00 | 3.40 | 0 | 25 | 0 |" in pool
    assert "| overall | 2.38 | 3.25 | 0 | 25 | 15 |" in held    # the test split ties here
    assert "| | original agent | agent-clean | original agent wins" in leak
    assert "| overall | 4.00 | 2.00 | 15 | 0 | 0 |" in leak


def test_confirm_refuses_to_start_when_a_table_could_not_be_built(tmp_path, monkeypatch):
    import json

    import pytest

    from consultant.evals import confirm, run_system
    ids = _confirm_env(tmp_path, monkeypatch)
    monkeypatch.setattr(run_system, "run_cases", lambda *a: pytest.fail("spent calls"))
    (tmp_path / "dev_split.json").write_text(json.dumps({**ids, "confirm": ["other"]}))
    with pytest.raises(SystemExit, match="does not match"):
        confirm.main()
    (tmp_path / "dev_split.json").write_text(json.dumps(ids))
    for name in ("agent-dev", "opus-dev", "agent-test", "baseline-opus-test"):
        (tmp_path / name).mkdir()
    with pytest.raises(SystemExit, match="expected 30 cases"):
        confirm.main()
    monkeypatch.setattr(confirm, "models_config", lambda: {"roles": dict.fromkeys(
        ("agent", "baseline", "judge"), {"model": "claude_cli/sonnet"})})
    with pytest.raises(SystemExit, match="CONSULTANT_MODELS_FILE"):
        confirm.main()


def test_backtests_run_the_agent_as_of_the_date_on_duckduckgo(tmp_path, monkeypatch,
                                                              fake_research):
    from consultant.evals import backtests

    class Scorer(AgentLLM):
        def BacktestVerdict(self, user):
            assert "WHAT HAPPENED" in user and "AS OF" in user
            return {"call_correct": True, "key_points_found": [True, False, True],
                    "calibration": 4, "evidence_quality": 3, "justification": "ok"}
    turns = [{"action": "research", "content": "What was Acme's revenue?"},
             {"action": "finish", "content": "Hold prices."}]
    monkeypatch.setattr(backtests, "OUT", tmp_path / "bt")
    monkeypatch.setattr(backtests, "ROOT", tmp_path)
    (tmp_path / "eval_results").mkdir()
    import yaml
    real = yaml.safe_load(backtests.BACKTESTS.read_text(encoding="utf-8"))
    assert all(b["verified"] and b["sources"] for b in real["backtests"])  # checked 2026-12-15
    path = tmp_path / "bt.yaml"                    # the same three, unverified, for the skip
    path.write_text(yaml.safe_dump({"backtests": [b | {"verified": False}
                                                  for b in real["backtests"]]}))
    out = backtests.run(path=path, llm=Scorer([]), web=WEB, root=tmp_path / "eng")
    assert out["done"] == 0 and len(out["skipped_unverified"]) == 3   # all unverified
    out = backtests.run(path=path, include_unverified=True, llm=Scorer(turns * 3), web=WEB,
                        root=tmp_path / "eng")
    assert out["done"] == 3 and out["calls_correct"] == 3
    assert abs(out["key_point_recall"] - 2 / 3) < 1e-9
    assert FakeRA.as_of and FakeRA.backends == ["ddg"] * 3   # agent-real's claude backend off


def test_rejudge_rescores_a_finished_run_without_rerunning_it(tmp_path, monkeypatch):
    import json

    from consultant.evals import run_system
    from consultant.evals.judge import OUTCOME, PROCESS

    class Judge(AgentLLM):
        def __init__(self, score, turns=()):
            super().__init__(turns)
            self.score = score

        def ProcessVerdict(self, user):
            return {k: {"justification": "j", "score": self.score} for k in PROCESS}

        def OutcomeVerdict(self, user):
            return {k: {"justification": "j", "score": self.score} for k in OUTCOME}
    monkeypatch.setattr(run_system, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(run_system, "load_cases", lambda split: [BAKERY])
    turns = [t for t in CASE_TURNS if t["action"] != "research"]
    row = run_system.run_case(Judge(2, turns), BAKERY, tmp_path / "engagements" / "sys")
    (tmp_path / "results" / "sys").mkdir(parents=True)
    (tmp_path / "results" / "sys" / f"{BAKERY.id}.json").write_text(json.dumps(row))
    llm = Judge(4)
    monkeypatch.setattr(run_system, "LLM", lambda **k: llm)
    [new] = run_system.rejudge("sys")
    judged = PROCESS + OUTCOME
    assert all(new["scores"][k] == 4 for k in judged) and all(row["scores"][k] == 2
                                                              for k in judged)
    assert new["scores"]["efficiency"] == row["scores"]["efficiency"]  # measured: unchanged
    assert set(llm.calls) == {"ProcessVerdict", "OutcomeVerdict"}   # judge calls only


def test_concise_profile_changes_only_the_write_up(tmp_path, fake_research):
    import pydantic

    from consultant.agents import storyliner
    from consultant.deliverables import answer_md

    class ConciseLLM(AgentLLM):
        def structured(self, role, msgs, schema):
            if schema.__name__ in ("StoryDraft", "ConciseDraft"):
                self.story_systems = [*getattr(self, "story_systems", []),
                                      (schema.__name__, msgs[0]["content"])]
            return super().structured(role, msgs, schema)

        ConciseDraft = AgentLLM.StoryDraft

    runs = {}
    for prof in ("agent-clean", "agent-concise"):
        llm = ConciseLLM(CASE_TURNS)
        ag, ws, _ = case_agent(tmp_path, llm, profile=prof, eid=prof)
        ag.run()
        runs[prof] = (llm, ws)
    (plain, _), (concise, ws) = runs["agent-clean"], runs["agent-concise"]
    assert plain.prompts == concise.prompts                      # same investigation: cache replays
    assert plain.story_systems == [("StoryDraft", plain.story_systems[0][1])]
    assert storyliner.CONCISE not in plain.story_systems[0][1]
    assert concise.story_systems == [("ConciseDraft", plain.story_systems[0][1]
                                      + storyliner.CONCISE)]
    d = concise.StoryDraft("")
    with pytest.raises(pydantic.ValidationError):                # caveat lists are capped
        storyliner.ConciseDraft(**d | {"risks": ["a", "b", "c", "d"]})
    md = answer_md(ws, storyliner.Draft(**d))                    # empty sections are left out
    assert "## Risks" in md and "## Open questions" not in md and "- none" not in md


def test_rewrite_reruns_only_the_write_up_on_a_saved_investigation(tmp_path, fake_research):
    from consultant.evals import rewrite

    class Rewriter(AgentLLM):
        def structured(self, role, msgs, schema):
            assert schema.__name__ not in ("AgentTurn", "BriefOut"), "investigation re-ran"
            return super().structured(role, msgs, schema)

        ConciseDraft = AgentLLM.StoryDraft

    src = tmp_path / "src"
    src.mkdir()
    ag, ws, _ = case_agent(src, AgentLLM(CASE_TURNS), profile="agent-clean", eid="case-x")
    ag.run()
    assert (src / "case-x" / "deliverables").exists() and "story0" in ws.state.steps_done
    new = rewrite.prepare(src / "case-x", tmp_path / "dst", "agent-concise")
    assert new.state.profile == "agent-concise" and new.state.steps_done == ["verify"]
    assert not (tmp_path / "dst" / "case-x" / "deliverables").exists()
    assert new.state.notes["agent_final"] == ws.state.notes["agent_final"]
    llm = Rewriter([])                                           # no agent turns scripted
    ag2, ws2, _ = case_agent(tmp_path / "dst", llm, eid="case-x")
    out = ag2.run()
    assert "ConciseDraft" in llm.calls and "StoryDraft" not in llm.calls
    assert out["final"] == ws.state.notes["agent_final"] and ws2.state.deliverables
    again = rewrite.prepare(src / "case-x", tmp_path / "dst", "agent-concise")
    assert "deliver" in again.state.steps_done                   # resumable: not re-prepared
