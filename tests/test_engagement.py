"""Offline: the scripted LLM the agent tests build on, the partner review and its eval, and
the draft picker. Fictional bakery case."""

import re
from contextlib import contextmanager

import pytest

from consultant.agent import Agent, best_reviewed
from consultant.agents.partner import Review, review
from consultant.evals.simulator import Interviewer, Match
from consultant.research.extract import numbers_in
from consultant.tracing import BudgetExceeded
from consultant.workspace import Workspace
from tests.test_simulator import BAKERY

KEYWORDS = {"profit": 0, "sell": 1, "constraint": 2, "cost": 4, "price": 5, "butter": 6,
            "footfall": 7}


class ScriptedLLM:
    """Returns canned outputs per schema; records calls. `fail_on` raises BudgetExceeded."""

    def __init__(self, fail_on: str | None = None, forbid_calls: bool = False):
        self.calls: list[str] = []
        self.reviews = 0
        self.fail_on, self.forbid = fail_on, forbid_calls

    @contextmanager
    def scoped(self, budget):
        yield

    def structured(self, role, msgs, schema):
        name = schema.__name__
        if self.forbid:
            raise AssertionError(f"unexpected LLM call on resume: {name}")
        self.calls.append(name)
        if name == self.fail_on:
            raise BudgetExceeded("tokens budget: scripted")
        user = msgs[-1]["content"]
        return schema(**getattr(self, name)(user))

    def Match(self, user):
        q = user.split("CANDIDATE:")[-1].lower()
        return {"reasoning": "", "item_ids": [i for k, i in KEYWORDS.items() if k in q][:1]}

    def Scope(self, user):
        return {"restated_question": "Why have the bakery's profits fallen, and what should it do?",
                "objective": "restore profit", "success_metric": "profit back to prior level",
                "horizon": "18 months", "constraints": [], "client_prior":
                "customers are leaving", "clarifying_questions":
                ["How much have profits dropped, and by when must it be fixed?",
                 "Where does the client sell and what does it sell?"],
                "case_type": "profitability", "industry": "Food retail", "entity": "Bakery"}

    def PageFacts(self, user):
        excerpt = user.split("EXCERPT:\n", 1)[1]
        part = next(p for p in re.split(r"[;.]\s", excerpt) if numbers_in(p))
        return {"facts": [{"claim": part, "metric": "case_number", "value": numbers_in(part)[0],
                           "unit": "", "entity": "Bakery", "period": "", "quote": part}]}

    def TreePlan(self, user):
        return {"nodes": [{"id": "T", "text": "Profit", "parent": None},
                          {"id": "T1", "text": "Revenue", "parent": "T"},
                          {"id": "T2", "text": "Costs", "parent": "T"}],
                "hypotheses": [
                    {"id": "H1", "statement": "Ingredient costs rose", "branch_id": "T2",
                     "priority": 1, "test": "cost lines over time",
                     "questions": ["How did each cost line change?", "How is butter bought?"]},
                    {"id": "H2", "statement": "Prices lag competitors", "branch_id": "T1",
                     "priority": 1, "test": "price benchmark",
                     "questions": ["How do our prices compare with rivals?"]},
                    {"id": "H3", "statement": "Customers are leaving", "branch_id": "T1",
                     "priority": 2, "test": "footfall trend",
                     "questions": ["Has footfall changed?"]}]}

    def Assessment(self, user):
        return {"updates": [
                    {"id": "H1", "status": "supported", "evidence": ["F3", "F999"],
                     "reasoning": "ingredients +30%"},
                    {"id": "H2", "status": "supported", "evidence": ["F5"], "reasoning": "x"},
                    {"id": "H3", "status": "killed", "evidence": ["F1"], "reasoning": "steady"}],
                "analyses_needed": ["Count the quantitative facts available"],
                "next_questions": [], "new_hypotheses": [], "done": True}

    def AnalysisCode(self, user):
        return {"name": "fact count", "purpose": "audit",
                "code": "RESULT = {'n_numeric_facts': len(FACTS)}"}

    def Draft(self, user):
        return {"answer": "Unhedged butter costs and frozen prices cut profit.",
                "arguments": [{"title": "Ingredient costs drove the decline",
                               "text": "Costs rose.", "refs": ["F3", "A1"]}],
                "risks": ["Competitors may cut prices"], "next_steps": ["Contract butter"],
                "open_questions": [], "confidence": "medium",
                "slides": [{"action_title": "Butter costs, not customers, cut profit",
                            "points": ["costs up"], "refs": ["F3"]}]}

    def StoryDraft(self, user):  # what the storyliner asks for: Draft + answer-first fields
        return {"confidence_reason": "two client facts and one analysis agree",
                "key_evidence": ["F3", "A1"], "would_change": ["butter prices fall back"],
                **self.Draft(user)}

    def Review(self, user):
        self.reviews += 1
        major = self.reviews == 1
        return {"issues": [{"kind": "unsupported_claim", "severity": "major", "where": "arg 1",
                            "detail": "no number"}] if major else [],
                "strongest_counterargument": "maybe footfall", "ceo_questions": ["a", "b", "c"],
                "agrees_with_client_prior": False, "prior_agreement_justified": False,
                "verdict": "revise" if major else "approve"}


def test_partner_flags_unjustified_agreement_with_client_prior():
    class L:
        def structured(self, role, msgs, schema):
            return Review(issues=[], strongest_counterargument="", ceo_questions=[],
                          agrees_with_client_prior=True, prior_agreement_justified=False,
                          verdict="approve")
    r = review(L(), "q", "it's the competition", "draft", "evidence")
    assert r.verdict == "revise" and r.blocking()[0].kind == "client_pleasing"


def test_case_mode_requires_interviewer(tmp_path):
    ws = Workspace.create("x", root=tmp_path, mode="case")
    with pytest.raises(ValueError):
        Agent(ScriptedLLM(), ws)


def test_interviewer_match_schema_used(tmp_path):
    iv = Interviewer(BAKERY, ScriptedLLM())
    assert iv.ask("How do our prices compare with rivals?") == BAKERY.data_reveals[2].data
    assert Match  # schema shared with the simulator


def test_partner_eval_scoring_is_strict(tmp_path):
    from consultant.evals import partner_eval

    class FakePartner:
        """Names the planted flaw for 4 kinds; for maths it only says 'revise' generically."""
        def structured(self, role, msgs, schema):
            draft = msgs[-1]["content"].lower()
            kind = next((k for k, cue in [("unsupported_claim", "market share fell"),
                                         ("maths", "25% increase"),
                                         ("non_sequitur", "open five new outlets"),
                                         ("missing_branch", "renegotiate leases"),
                                         ("client_pleasing", "as the client suspected")]
                         if cue in draft), None)
            issues = []
            if kind and kind != "maths":
                issues = [{"kind": kind, "severity": "major", "where": "x", "detail": "y"}]
            elif kind == "maths":
                issues = [{"kind": "other", "severity": "minor", "where": "x", "detail": "y"}]
            return Review(issues=issues, strongest_counterargument="", ceo_questions=[],
                          agrees_with_client_prior=False, prior_agreement_justified=True,
                          verdict="revise" if kind else "approve")
    import consultant.evals.partner_eval as pe
    pe.ROOT = tmp_path
    out = partner_eval.run(FakePartner())
    # 4/5 is a fail since the gate needs every planted flaw caught as blocking
    assert out["caught"] == 4 and not out["pass"] and out["clean_verdict"] == "approve"
    assert [r["kind"] for r in out["rows"] if not r["caught"]] == ["maths"]


def test_partner_approves_clean_with_comments_and_blocks_every_planted_flaw(tmp_path,
                                                                             monkeypatch):
    # The clean fixture used to be rejected on framing points labelled major ("conflates the
    # cost rise with the profit impact", product mix). Comments must not block; each planted
    # flaw must block even if the model itself says approve.
    from consultant.agents import partner
    from consultant.evals import partner_eval as pe
    CUES = [("unsupported_claim", "market share fell"), ("maths", "25% increase"),
            ("non_sequitur", "open five new outlets"), ("missing_branch", "renegotiate leases"),
            ("client_pleasing", "as the client suspected")]
    comments = [{"kind": "framing", "severity": "major", "where": "Argument 1",
                 "detail": "conflates the cost increase with the profit impact"},
                {"kind": "emphasis", "severity": "major", "where": "Analysis",
                 "detail": "product mix deserves a mention"},
                {"kind": "unsupported_claim", "severity": "minor", "where": "Argument 2",
                 "detail": "spot-buying exposure is an inference"},
                {"kind": "wording", "severity": "minor", "where": "Answer", "detail": "tighten"}]

    class Partner:
        def structured(self, role, msgs, schema):
            draft = msgs[-1]["content"].split("DRAFT:")[1].split("EVIDENCE")[0].lower()
            kind = next((k for k, cue in CUES if cue in draft), None)
            issues = comments + ([{"kind": kind, "severity": "major", "where": "x",
                                   "detail": "planted"}] if kind else [])
            return schema(issues=issues, strongest_counterargument="c", ceo_questions=[],
                          agrees_with_client_prior=False, prior_agreement_justified=True,
                          verdict="approve" if kind else "revise")  # the model's own verdict
    monkeypatch.setattr(pe, "ROOT", tmp_path)
    out = pe.run(Partner())
    assert out["caught"] == 5 and out["clean_verdict"] == "approve" and out["pass"]
    assert len(out["clean_comments"]) == 4
    assert all(r["verdict"] == "revise" for r in out["rows"])
    r = partner.Review(issues=comments, strongest_counterargument="", ceo_questions=[],
                       agrees_with_client_prior=False, prior_agreement_justified=True,
                       verdict="approve")
    text = partner.format_review(r)
    assert "BLOCKING ISSUES (fix these):\n- none" in text and "conflates" in text


def test_partner_fixture_numbers_are_internally_consistent():
    # The clean draft used to say profits fell 20% while its own evidence implied -60%
    # (revenue 24, costs 19 -> 22); the partner rightly rejected it.
    import re

    import yaml

    from consultant.evals.partner_eval import SEEDED
    s = yaml.safe_load(SEEDED.read_text(encoding="utf-8"))
    acc = s["accounts"]
    for y in (0, 1):
        assert acc["revenue"][y] - acc["costs"][y] == acc["profit"][y]
        assert abs(sum(v[y] for v in acc["cost_lines"].values()) - acc["costs"][y]) < 1e-9
    pairs = {tuple(acc[k]) for k in ("revenue", "costs", "profit")}

    def pct(a, b):
        return (b - a) / a * 100
    # every cost line states both years (so the lines visibly sum to both totals; listing
    # only base-year values beside the current total read as 6 + 4 + 10 = 20, not 22) and
    # its "% change" matches the accounts
    for line, (a, b) in acc["cost_lines"].items():
        stated = re.search(rf"{line}[^;|]*?Rs {a:g} crore to Rs {b:g} crore \(([+-]?\d+)%\)"
                           rf"|{line}[^;|]*?Rs {a:g} crore flat", s["evidence"])
        assert stated, line
        assert stated.group(1) is not None or a == b, line
        assert stated.group(1) is None or abs(float(stated.group(1)) - pct(a, b)) < 0.5, line
    assert re.search(rf"Profits fell {-pct(*acc['profit']):g}%", s["evidence"])
    a1 = re.search(r"'base_cost_cr': (\S+), 'current_cost_cr': (\S+), 'increase_pct': (\S+)}",
                   s["evidence"])
    assert (float(a1[1]), float(a1[2])) == tuple(acc["costs"])
    assert abs(float(a1[3]) - pct(*acc["costs"])) < 0.01
    # every "from Rs A to Rs B" names a real pair; a % stated with it must be right,
    # except in the draft seeded with the maths flaw, where it must be wrong
    move = re.compile(r"from Rs (\d+(?:\.\d+)?)(?: crore)? to Rs (\d+(?:\.\d+)?) crore"
                      r"(?:[ ,]*\(|, an? )?(-?\d+(?:\.\d+)?)?%?")
    texts = [("evidence", s["evidence"]), ("clean", s["clean"])] + \
        [(f["kind"], f["draft"]) for f in s["flawed"]]
    for name, text in texts:
        for m in move.finditer(text):
            a, b = float(m[1]), float(m[2])
            assert (a, b) in pairs, (name, m[0])
            if m[3] is not None:
                right = abs(abs(float(m[3])) - abs(pct(a, b))) < 0.5
                assert right == (name != "maths"), (name, m[0])
    maths = next(f["draft"] for f in s["flawed"] if f["kind"] == "maths")
    assert any(m[3] for m in move.finditer(maths))  # the seeded flaw is actually present


def test_best_reviewed_prefers_fewer_blocking_then_fewer_critical_then_later():
    from consultant.agents.partner import Issue

    def rv(*sevs):
        return Review(issues=[Issue(kind="maths", severity=s, where="", detail="")
                              for s in sevs], strongest_counterargument="", ceo_questions=[],
                      agrees_with_client_prior=False, prior_agreement_justified=True,
                      verdict="revise")
    d = None
    assert best_reviewed([(d, rv("major", "major")), (d, rv("major"))]) == 1
    assert best_reviewed([(d, rv("major")), (d, rv("critical"))]) == 0
    assert best_reviewed([(d, rv("major")), (d, rv("major"))]) == 1
    assert best_reviewed([(d, rv("minor", "minor")), (d, rv("major"))]) == 0  # minor: comment
