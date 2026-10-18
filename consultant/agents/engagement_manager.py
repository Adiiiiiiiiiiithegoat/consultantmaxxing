"""Engagement Manager: the orchestrator.

scope -> classify -> playbook + similar cases -> issue tree + ranked hypotheses -> [gather
evidence -> assess hypotheses -> run analyses] x N -> (real mode: verify citations) ->
storyline -> partner review (max 3 rounds) -> deliver.

Case mode: evidence comes from the interviewer simulator (the 'client'). Real mode: from
Research Associates on the open web. Every stage is a workspace step, so a killed run
resumes where it stopped. Budget: investigation gets 70% of the profile's tokens, synthesis
the rest, so a capped run still delivers (with open questions).

Ablation B (budget profile with `synthesis: single`): the storyliner writes from the full
context (_full_context) instead of the brief, and gets at most one revision.
"""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Literal

from pydantic import BaseModel, Field

from consultant import deliverables
from consultant.agents import analyst, interview, partner, storyliner
from consultant.agents.research_associate import ResearchAssociate
from consultant.config import profile as load_profile
from consultant.deliverables import repair
from consultant.deliverables.validate import validate_draft
from consultant.knowledge import playbooks
from consultant.knowledge.retrieval import Retriever, add_primer
from consultant.knowledge.schema import CaseType
from consultant.llm import StructuredOutputError
from consultant.research.extract import extract_facts
from consultant.research.fact_store import Fact
from consultant.research.verify import verify_facts
from consultant.research.web import Page
from consultant.tracing import Budget, BudgetExceeded
from consultant.workspace import Hypothesis, IssueNode, Workspace

MAX_REVIEW_ROUNDS = 3
INVESTIGATE_SHARE = 0.7
STALE_STOP = 2  # case mode: this many replies in a row with nothing new end the interview
NO_INFO = "I don't have that information"  # how the case interviewer declines


# ---- LLM output schemas -------------------------------------------------------------------
class Scope(BaseModel):
    restated_question: str = Field(description="the one decision/question to answer")
    objective: str
    success_metric: str
    horizon: str
    constraints: list[str]
    client_prior: str = Field(description="what the client already believes, if stated")
    clarifying_questions: list[str] = Field(max_length=5)
    case_type: CaseType
    industry: str
    entity: str = Field(description="client/company name if known, else a description")


class TreeNode(BaseModel):
    id: str
    text: str
    parent: str | None = None


class HypPlan(BaseModel):
    id: str = Field(description="H1, H2, ...")
    statement: str = Field(description="a falsifiable hypothesis")
    branch_id: str
    priority: int = Field(ge=1, le=3, description="1 = most likely/impactful")
    test: str = Field(description="the analysis or data that would prove/kill it")
    questions: list[str] = Field(max_length=4, description="data questions to ask/research")


class TreePlan(BaseModel):
    nodes: list[TreeNode] = Field(min_length=2)
    hypotheses: list[HypPlan] = Field(min_length=1, max_length=8)


class HypUpdate(BaseModel):
    id: str
    status: Literal["open", "supported", "killed", "needs_more"]
    evidence: list[str] = Field(description="evidence ids: F#, A#, S#")
    reasoning: str


class Assessment(BaseModel):
    updates: list[HypUpdate]
    analyses_needed: list[str] = Field(max_length=2, description="quantitative analyses to "
                                       "run now, as requests to the analyst")
    next_questions: list[str] = Field(max_length=4)
    new_hypotheses: list[HypPlan] = Field(default_factory=list, max_length=2)
    done: bool = Field(description="true if priority hypotheses are resolved")


SCOPE_SYS = ("You are the engagement manager at a strategy consultancy. Scope the client's "
             "problem: restate it as one question, with objective, success metric, horizon and "
             "constraints; note any belief the client already holds about the answer; list the "
             "clarifying questions that most change the approach; classify the case type.")
PLAN_SYS = ("Build a MECE issue tree for the question (flat list of nodes with parent ids; "
            "root has parent null) and 3-6 falsifiable hypotheses on its most likely branches, "
            "ranked. Each hypothesis says what would prove or kill it and which data questions "
            "to ask. Avoid simply adopting the client's initial belief: include competing "
            "explanations. Unless this is a case interview (then follow the CASE INTERVIEW "
            "note), data questions must be self-contained search questions: name the "
            "company/entity, the metric and the period (e.g. 'Acme Ltd consolidated EBITDA "
            "margin FY2023-24'), never 'the company'. If the client did not state the "
            "direction or size of a change, the top-priority question must establish it "
            "before any hypothesis explains it.")
ASSESS_SYS = ("Update every hypothesis from the evidence: supported, killed, needs_more or "
              "open, citing evidence ids (F#, A#, S#). Only facts (F#) or analyses (A#) can "
              "support or kill a hypothesis; estimates (S#) alone leave it needs_more. Never "
              "cite an id that isn't listed. Ask "
              "for quantitative analyses where numbers would settle a hypothesis. Propose the "
              "next questions for unresolved priority hypotheses. Set done when the priority "
              "hypotheses are resolved or more evidence would not change the answer.")
# case mode: the questions go to the client in conversation, not to a search engine
CASE_QUESTIONS = ("CASE INTERVIEW: your questions go to the client, in conversation. Write "
                  "each as one short question with one subject, the way you would say it to "
                  "the client, not a search query. Never ask what the evidence already "
                  "answers or what is in ALREADY ASKED; fewer, sharper questions are better.")
RESPOND_SYS = ("You are the candidate in a consulting case interview. The interviewer's last "
               "message asks you something or tells you what to look at next. Answer it "
               "directly first: your structure or your hypotheses for that point, in 2-4 short "
               "sentences that use what the client has already told you. Then, only if you "
               "need data to test them, ask for the single most useful piece in one short "
               "question. Never repeat a question already asked.")


RECONCILE = (
    "Build ONE reconciled decision model for the client question below. It replaces the "
    "earlier analyses listed, which disagree with each other on their assumptions. Use one "
    "consistent set of inputs from the client's data (FACTS) and labelled estimates. In "
    "RESULT put: 'inputs' (dict: input name -> value, every number the model uses), "
    "'assumptions' (list of strings: each modelling choice and its source, e.g. which reading "
    "of an ambiguous client statement you took and why the client's data supports it), "
    "'options' (dict: each option the client is weighing, or each driver for a diagnosis -> "
    "its value on the success metric), 'best' (the option the numbers favour) and "
    "'sensitivities' (dict: the alternative readings where the earlier analyses disagreed -> "
    "the resulting option values). Never invent data.")


class CandidateTurn(BaseModel):
    message: str = Field(description="what you say to the interviewer")


def fallback_draft(ws: Workspace) -> storyliner.Draft:
    """Deterministic draft when no LLM draft could be written (budget exhausted). Still a best
    answer: the best-supported hypothesis (supported first, then most evidence, then
    priority), at low confidence, with what would change it. Claims nothing new."""
    st = ws.state
    rank = {"supported": 0, "needs_more": 1, "open": 2, "killed": 3}
    live = sorted((h for h in st.hypotheses if h.status != "killed"),
                  key=lambda h: (rank[h.status], -len(h.evidence_fact_ids + h.analysis_ids),
                                 h.priority))
    status = "; ".join(f"{h.id} {h.status}: {h.statement}" for h in st.hypotheses) or "none"
    if live:
        best = live[0]
        answer = (f"Best current answer (low confidence): act on {best.id}, '{best.statement}', "
                  f"the best-supported explanation so far ({best.status}).")
        refs = [f"F{i}" for i in best.evidence_fact_ids] + list(best.analysis_ids)
        change = [f"Evidence against {best.id}"] + [f"Evidence for {h.id}: {h.statement}"
                                                    for h in live[1:3]]
    else:
        answer = "No hypothesis survived the investigation; no recommendation can be grounded."
        refs, change = [], ["Any new evidence on the open questions"]
    return storyliner.Draft(
        answer=answer,
        arguments=[storyliner.Argument(title="Investigation was cut short by the budget cap",
                                       text=f"Hypothesis status so far: {status}.",
                                       refs=refs)],
        risks=["Conclusions here are incomplete."],
        next_steps=["Resume with a larger budget to test the recommendation."],
        open_questions=list(st.open_questions), confidence="low", slides=[],
        confidence_reason="the budget ran out before synthesis; this rests on hypothesis "
                          "status, not a full write-up",
        key_evidence=refs[:3], would_change=change)


def best_reviewed(reviewed: list[tuple[storyliner.Draft, "partner.Review"]]) -> int:
    """Index of the draft to ship: fewest blocking issues, then fewest critical ones, then
    the later draft (it has absorbed more review). The last draft used to ship, even when its
    own review found it worse than an earlier one."""
    def key(i: int):
        blocking = reviewed[i][1].blocking()
        return len(blocking), sum(b.severity == "critical" for b in blocking), -i
    return min(range(len(reviewed)), key=key)


def evidence_text(ws: Workspace, verified_only: bool = False, limit: int = 60) -> str:
    """Compact evidence list shared by the EM, storyliner and partner (context management:
    ids and short claims, not raw pages)."""
    eid = ws.state.engagement_id
    facts = ws.facts.eligible(eid) if verified_only else ws.facts.facts(eid)
    # client replies are the case data: always all of them, in full (cut to 220 chars they
    # showed ~82 chars of each reply); web facts are clipped and limited to the latest
    client = [f for f in facts if f.source_type == "client"]
    web = [f for f in facts if f.source_type != "client"][-limit:]
    rows = [f"F{f.id}: {f.claim if f.source_type == 'client' else f.claim[:220]} | "
            f"value={f.value} {f.unit} | period={f.period}"
            + (f" | basis={f.basis}" if f.basis else "") + f" | source={f.source_type}"
            for f in sorted(client + web, key=lambda f: f.id)]
    model = ws.state.notes.get("model", {}).get("id")

    def analysis(a) -> str:
        if not a.ok:
            return f"A{a.id[1:]}: {a.name} FAILED ({a.error})"
        if a.superseded_by:
            return f"A{a.id[1:]}: {a.name} SUPERSEDED by {a.superseded_by} (don't cite)"
        tag = " (RECONCILED DECISION MODEL: the numbers to use)" if a.id == model else ""
        return f"A{a.id[1:]}{tag}: {a.name} -> {a.result}"
    rows += [analysis(a) for a in ws.state.analyses]
    rows += [f"S{a.id}: {a.name} = {a.value} {a.unit} (estimate: {a.rationale[:100]})"
             for a in ws.facts.assumptions(eid)]
    return "\n".join(rows) or "(no evidence yet)"


def hypotheses_text(ws: Workspace) -> str:
    return "\n".join(f"{h.id} [p{h.priority}, {h.status}] {h.statement} | evidence: "
                     f"{h.evidence_fact_ids + h.analysis_ids}" for h in ws.state.hypotheses)


class Engagement:
    def __init__(self, llm, ws: Workspace, *, interviewer=None, web=None,
                 retriever: Retriever | None = None,
                 checkpoint: Callable[[str, Workspace], str | None] | None = None,
                 role: str = "engagement_manager", as_of: str | None = None):
        self.llm, self.ws, self.iv, self.web = llm, ws, interviewer, web
        self.as_of = as_of  # backtests: research only sources dated on/before this
        self.retriever = retriever or Retriever.load()
        self.checkpoint, self.role = checkpoint, role
        self.prof = load_profile(ws.state.profile)
        cap = self.prof["max_tokens"]
        self.investigate = Budget({"tokens": int(cap * INVESTIGATE_SHARE),
                                   "calls": self.prof["max_calls"],
                                   "searches": self.prof["max_searches"],
                                   "pages": self.prof["max_pages"]})
        # synthesis is guaranteed the rest of the cap; it also gets whatever investigation
        # leaves unspent (set in run(), once investigation is over)
        self.synthesis = Budget({"tokens": cap - int(cap * INVESTIGATE_SHARE)})
        if ws.state.mode == "case" and interviewer is None:
            raise ValueError("case mode needs an interviewer (the simulated client)")

    # ---- helpers ---------------------------------------------------------------------
    def _ask(self, system: str, user: str, schema, role: str | None = None):
        return self.llm.structured(role or self.role, [{"role": "system", "content": system},
                                                       {"role": "user", "content": user}],
                                   schema)

    def _feedback(self, stage: str) -> str:
        fb = self.checkpoint(stage, self.ws) if self.checkpoint else None
        if fb:
            self.ws.decide("client", f"feedback at {stage}", fb)
        return fb or ""

    def _client_fact(self, question: str, reply: str) -> list[int]:
        """Store a client (interviewer) answer as sourced facts: the reply itself, plus any
        numbers in it via the same verbatim-quote extractor used for web pages."""
        eid, src = self.ws.state.engagement_id, f"case://{self.iv.case.id}/interviewer"
        # the reply itself is the claim, whole; a reply already on file is the same fact
        same = [f.id for f in self.ws.facts.facts(eid)
                if f.source_type == "client" and f.claim == reply]
        if same:
            return same
        base = dict(engagement_id=eid, source_url=src, source_title="Client (case data)",
                    source_type="client", credibility=5)
        ids = [self.ws.facts.add(Fact(claim=reply, quote=reply, **base))]
        if any(ch.isdigit() for ch in reply):
            page = Page(src, "Client (case data)", reply)
            found, _ = extract_facts(self.llm, page, question)
            ids += [self.ws.facts.add(Fact(**base, **pf.model_dump())) for pf in found]
        for i in ids:
            self.ws.facts.set_verified(i, True, "client-provided case data")
        return ids

    # ---- case-mode interview: a conversation, not a data API ----------------------------
    def _interview_over(self) -> bool:
        """Two replies in a row with nothing new end the interview; max_questions is only a
        ceiling (the first Claude run spent all 12 in every case, 58-92% of them wasted)."""
        n = self.ws.state.notes
        return (n.get("stale_run", 0) >= STALE_STOP
                or len(self.iv.log) >= self.prof.get("max_questions", 10))

    def _turn(self, message: str) -> str:
        """Say one thing to the interviewer; store what's new; track replies with nothing new."""
        st = self.ws.state
        seen = {e["reply"] for e in self.iv.log}
        reply = self.iv.ask(message)
        new = not reply.startswith(NO_INFO) and reply not in seen
        if new:
            self._client_fact(message, reply)
        st.notes["stale_run"] = 0 if new else st.notes.get("stale_run", 0) + 1
        st.notes["interview_log"] = self.iv.log  # survives a mid-run kill
        self.ws.save()
        return reply

    def _respond(self, prompt: str) -> str:
        """Answer the interviewer's prompt with a structure or hypotheses (guided cases only
        hand over their data to a candidate who engages with the prompt)."""
        convo = "\n".join(f"CANDIDATE: {e['question']}\nINTERVIEWER: {e['reply']}"
                          for e in self.iv.log)
        return self._ask(RESPOND_SYS, f"CASE: {self.ws.state.problem_statement}\n"
                                      f"HYPOTHESES:\n{hypotheses_text(self.ws) or '(none yet)'}"
                                      f"\n\nCONVERSATION SO FAR:\n{convo}\n\nINTERVIEWER'S LAST "
                                      f"MESSAGE: {prompt}", CandidateTurn).message

    def _ask_client(self, questions: list[str]) -> None:
        st = self.ws.state
        for q in questions:
            if self._interview_over():
                st.open_questions.append(q)
                continue
            asked = [e["question"] for e in self.iv.log]
            if interview.search_style(q) or interview.repeats(q, asked):
                st.notes.setdefault("not_asked", []).append(q)  # a search query, or a re-ask
                continue
            reply = self._turn(q)
            while (interview.prompts_candidate(reply) and not reply.startswith(NO_INFO)
                   and not self._interview_over()):
                reply = self._turn(self._respond(reply))

    def _case_note(self) -> str:
        """Case mode: questions are said to the client (the plan prompt asks for search
        queries, which went to the client and were never answered) and not repeated."""
        if self.ws.state.mode != "case":
            return ""
        asked = "\n".join(f"- {e['question']}" for e in self.iv.log) or "(nothing yet)"
        over = ("\nThe interview is over (the client had nothing new): propose no questions."
                if self._interview_over() else "")
        return f"\n\n{CASE_QUESTIONS}{over}\nALREADY ASKED:\n{asked}"

    def _research(self, questions: list[str], hid: str | None = None) -> None:
        eid = self.ws.state.engagement_id
        caps = {"searches": 3, "pages": 6, "tokens": 20000}

        sc = self.ws.state.scope
        context = (f"CLIENT / ENTITY: {sc.get('entity', '')} | INDUSTRY: "
                   f"{sc.get('industry', '')} | ENGAGEMENT QUESTION: "
                   f"{sc.get('restated_question', '')}")

        def one(q):
            ra = ResearchAssociate(self.llm, self.web, self.ws.facts, eid, caps=caps,
                                   as_of=self.as_of)
            return ra.research(q, hypothesis_id=hid, context=context)
        with ThreadPoolExecutor(max_workers=2) as pool:  # parallel, still rate-limited
            for res in pool.map(one, questions):
                for kind in ("tokens", "calls", "searches", "pages"):
                    self.investigate.charge(kind, res.spent.get(kind, 0))
                if res.brief.value is None and not res.facts:
                    self.ws.state.open_questions.append(res.question)
        self.ws.save()

    # ---- steps -----------------------------------------------------------------------
    def _scope(self) -> dict:
        st = self.ws.state
        if st.mode == "case":
            st.problem_statement = self.iv.opening()
        sc = self._ask(SCOPE_SYS, f"CLIENT PROBLEM: {st.problem_statement}", Scope)
        st.case_type = sc.case_type
        st.scope = sc.model_dump()
        if st.mode == "case":
            self._ask_client(sc.clarifying_questions)
        else:
            fb = self._feedback("scoping")
            if not fb:
                st.open_questions += [f"(unanswered scoping) {q}" for q in
                                      sc.clarifying_questions]
            else:
                st.scope["client_answers"] = fb
        self.ws.decide("engagement_manager", f"classified as {sc.case_type}",
                       sc.restated_question)
        return st.scope

    def _plan(self) -> dict:
        st = self.ws.state
        similar = self.retriever.similar_cases(st.problem_statement, 3)
        refs = "\n".join(f"- {h.doc.title} ({h.doc.meta['case_type']}): {h.doc.text[:300]} "
                         f"| structure used: {h.doc.meta['structure'][:300]}" for h in similar)
        user = (f"QUESTION: {self._question()}\nSCOPE: {st.scope}\n"
                f"EVIDENCE SO FAR:\n{evidence_text(self.ws)}\n\nPLAYBOOK:\n"
                f"{playbooks.playbook(st.case_type)}\n\nSIMILAR PAST CASES (patterns only):\n"
                f"{refs or '(none)'}" + self._case_note())
        plan = self._ask(PLAN_SYS, user, TreePlan)
        nodes = {n.id: IssueNode(id=n.id, text=n.text) for n in plan.nodes}
        root = None
        for n in plan.nodes:
            if n.parent and n.parent in nodes:
                nodes[n.parent].children.append(nodes[n.id])
            elif root is None:
                root = nodes[n.id]
        self.ws.set_tree(root, [Hypothesis(id=h.id, statement=h.statement,
                                           branch_id=h.branch_id, priority=h.priority,
                                           notes=f"test: {h.test}") for h in plan.hypotheses])
        st.notes["questions"] = {h.id: h.questions for h in plan.hypotheses}
        self._feedback("hypotheses")
        return {"similar_cases": [h.doc.id for h in similar]}

    def _iterate(self, i: int) -> dict:
        st = self.ws.state
        open_h = sorted([h for h in st.hypotheses if h.status in ("open", "needs_more")],
                        key=lambda h: h.priority)[:3]
        pending = st.notes.get("questions", {})
        questions = [q for h in open_h for q in pending.get(h.id, [])[:2]]
        questions += st.notes.get(f"iter{i - 1}", {}).get("next_questions", [])
        questions = list(dict.fromkeys(questions))[:self.prof.get("max_research", 4)]
        if st.mode == "case":
            self._ask_client(questions)
        elif questions:
            self._research(questions, open_h[0].id if open_h else None)
        for h in open_h:
            pending.pop(h.id, None)
        a = self._ask(ASSESS_SYS, f"QUESTION: {self._question()}\nHYPOTHESES:\n"
                                  f"{hypotheses_text(self.ws)}\n\nEVIDENCE:\n"
                                  f"{evidence_text(self.ws)}" + self._case_note(), Assessment)
        known = self._known_refs()
        for u in a.updates:
            if any(h.id == u.id for h in st.hypotheses):
                facts = [int(r[1:]) for r in u.evidence if r in known and r[0] == "F"]
                grounded = facts or any(r in known and r[0] == "A" for r in u.evidence)
                status = u.status
                if status in ("supported", "killed") and not grounded:
                    status = "needs_more"  # estimates alone can't settle a hypothesis
                self.ws.update_hypothesis(u.id, status=status, evidence_fact_ids=facts,
                                          notes=u.reasoning)
        for h in a.new_hypotheses:
            if not any(x.id == h.id for x in st.hypotheses):
                st.hypotheses.append(Hypothesis(id=h.id, statement=h.statement,
                                                branch_id=h.branch_id, priority=h.priority))
                pending[h.id] = h.questions
        for req in a.analyses_needed:
            try:
                analyst.analyse(self.llm, self.ws, req, [h.id for h in open_h])
            except StructuredOutputError as e:  # one failed analysis isn't fatal
                self.ws.decide("analyst", f"analysis failed: {req[:120]}", str(e))
        resolved = all(h.status in ("supported", "killed") for h in st.hypotheses
                       if h.priority == 1)
        return {"next_questions": a.next_questions, "done": a.done or resolved}

    def _repair(self, d: storyliner.Draft) -> dict:
        """Targeted pass on validator flags; any number still flagged is removed as unverified
        (the validator's points in the last review are then settled, so they're dropped)."""
        d, removed = repair.repair(self.llm, self.ws, d, evidence_text(self.ws, verified_only=True))
        st = self.ws.state
        st.notes["unverified_removed"] = removed
        st.notes["unresolved_review"] = [i for i in st.notes.get("unresolved_review") or []
                                         if not i["detail"].startswith("[validator]")]
        if removed:
            self.ws.decide("system", "removed unverified figures", "; ".join(removed))
        return d.model_dump()

    def _reconcile(self) -> dict:
        """One decision model before synthesis: p033 had 10 analyses on conflicting
        assumptions and the drafts swung between whichever one the last review favoured.
        The earlier analyses stay on file (and in model.xlsx) but are marked superseded."""
        st = self.ws.state
        ok = [a for a in st.analyses if a.ok and not a.superseded_by]
        if len(ok) < 2:
            return {"id": ok[0].id if ok else None, "note": "nothing to reconcile"}
        earlier = "\n".join(f"- {a.id} {a.name}: {a.purpose} -> "
                            f"{json.dumps(a.result, default=str)[:600]}" for a in ok)
        request = (f"{RECONCILE}\n\nCLIENT QUESTION: {self._question()}\nSUCCESS METRIC: "
                   f"{st.scope.get('success_metric', '')}\n\nEARLIER ANALYSES:\n{earlier}")
        try:
            rec = analyst.analyse(self.llm, self.ws, request,
                                  [h.id for h in st.hypotheses if h.priority == 1])
        except StructuredOutputError as e:
            self.ws.decide("analyst", "reconciled model failed", str(e))
            return {"id": None, "note": "failed"}
        if not (rec.ok and rec.result):
            return {"id": None, "note": f"failed: {rec.error}"}
        for a in ok:
            a.superseded_by = rec.id
        self.ws.decide("analyst", f"{rec.id} reconciles {', '.join(a.id for a in ok)}",
                       "one decision model on consistent inputs")
        return {"id": rec.id, "replaces": [a.id for a in ok]}

    def _known_refs(self) -> set[str]:
        eid = self.ws.state.engagement_id
        return ({f"F{f.id}" for f in self.ws.facts.facts(eid)}
                | {f"A{a.id[1:]}" for a in self.ws.state.analyses}
                | {f"S{a.id}" for a in self.ws.facts.assumptions(eid)})

    def _question(self) -> str:
        """The restated question plus the problem as the client stated it (restating can drop
        what the client said)."""
        st = self.ws.state
        return (f"{st.scope['restated_question']}\nAS THE CLIENT STATED THE PROBLEM: "
                f"{st.problem_statement}")

    def _brief(self) -> str:
        st = self.ws.state
        return (f"CLIENT QUESTION: {self._question()}\nOBJECTIVE: "
                f"{st.scope['objective']} | METRIC: {st.scope['success_metric']} | HORIZON: "
                f"{st.scope['horizon']}\nHYPOTHESES:\n{hypotheses_text(self.ws)}\n\n"
                f"EVIDENCE:\n{evidence_text(self.ws, verified_only=True)}\n\nOPEN QUESTIONS: "
                f"{'; '.join(st.open_questions) or 'none'}")

    def _full_context(self) -> str:
        """Ablation B (profile `synthesis: single`): what one writer sees instead of the brief:
        the problem as the client stated it, the whole interview, the decision model with its
        inputs and every fact in full (no hypotheses, no clipping)."""
        st, eid = self.ws.state, self.ws.state.engagement_id
        convo = "\n".join(f"CANDIDATE: {e['question']}\nINTERVIEWER: {e['reply']}"
                          for e in (self.iv.log if self.iv else [])) or "(no interview)"
        live = [a for a in st.analyses if a.ok and not a.superseded_by]
        model = "\n".join(f"A{a.id[1:]}: {a.name}: {a.purpose}\n"
                          f"{json.dumps(a.result, indent=1, default=str)}" for a in live)
        facts = "\n".join(f"F{f.id}: {f.claim} | value={f.value} {f.unit} | period={f.period}"
                          f" | source={f.source_type}" for f in self.ws.facts.facts(eid))
        return (f"THE CLIENT'S PROBLEM, AS STATED: {st.problem_statement}\n\nFULL INTERVIEW "
                f"TRANSCRIPT:\n{convo}\n\nRECONCILED DECISION MODEL (with its inputs):\n"
                f"{model or '(none)'}\n\nALL FACTS:\n{facts or '(none)'}")

    def _finalise_real_mode(self) -> dict:
        """Verify citations; teach the primer index about industries it didn't know."""
        st = self.ws.state
        stats = verify_facts(self.ws.facts, self.web, st.engagement_id, self.llm,
                             role="research_associate")
        ind = st.scope.get("industry", "")
        good = self.ws.facts.eligible(st.engagement_id)
        if ind and good and not self.retriever.has_industry(ind):
            add_primer(ind, "research_notes", "; ".join(f.claim for f in good[:15]),
                       [f.id for f in good[:15]])
        return stats

    def _review(self, d: storyliner.Draft) -> dict:
        """Partner review plus the deterministic validator: an untraceable number or a
        topic-only slide title is a major issue even if the partner missed it."""
        st = self.ws.state
        rv = partner.review(self.llm, self._question(),
                            st.scope.get("client_prior", ""), storyliner.render_text(d),
                            evidence_text(self.ws, verified_only=True))
        for i in validate_draft(self.ws, d):
            kind = {"no_action_title": "wording", "deferred_answer": "non_sequitur"}.get(
                i["kind"], "unsupported_claim")
            rv.issues.append(partner.Issue(kind=kind, severity="major", where=i["where"],
                                           detail=f"[validator] {i['detail']}"))
            rv.verdict = "revise"
        return rv.model_dump()

    # ---- run -------------------------------------------------------------------------
    def run(self) -> dict:
        ws, st = self.ws, self.ws.state
        stopped = None
        with self.llm.scoped(self.investigate):
            try:
                ws.step("scope", self._scope)
                ws.step("plan", self._plan)
                for i in range(self.prof.get("max_iterations", 2)):
                    out = ws.step(f"iter{i}", lambda i=i: self._iterate(i))
                    if out and out.get("done"):
                        break
            except BudgetExceeded as e:
                stopped = str(e)
                ws.decide("system", "investigation stopped: budget cap", stopped)
                st.open_questions.append("Investigation stopped at the budget cap; "
                                         "unresolved hypotheses remain open.")
                ws.save()
        if st.mode == "real" and self.web is not None:
            ws.step("verify", self._finalise_real_mode)
        draft, rv = None, None
        # ponytail: spend is noted per run; a run killed mid-investigation (quota) isn't counted
        st.notes["investigate_tokens"] = (st.notes.get("investigate_tokens", 0)
                                          + self.investigate.spent["tokens"])
        self.synthesis.limits["tokens"] = max(self.synthesis.limits["tokens"],
                                              self.prof["max_tokens"]
                                              - st.notes["investigate_tokens"])
        reviewed: list[tuple[storyliner.Draft, partner.Review]] = []
        single = self.prof.get("synthesis") == "single"  # ablation B: one writer, one revision
        brief, rounds = (self._full_context, 2) if single else (self._brief, MAX_REVIEW_ROUNDS)
        with self.llm.scoped(self.synthesis):
            try:
                ws.step("model", self._reconcile)
                draft = storyliner.Draft(**ws.step(
                    "story0", lambda: storyliner.write(self.llm, brief()).model_dump()))
                for r in range(rounds):
                    rv = partner.Review(**ws.step(f"review{r}", lambda d=draft: self._review(d)))
                    reviewed.append((draft, rv))
                    if rv.verdict == "approve" or r == rounds - 1:
                        break
                    draft = storyliner.Draft(**ws.step(
                        f"story{r + 1}", lambda rv=rv, d=draft: storyliner.write(
                            self.llm, brief(), partner.format_review(rv),
                            previous=d).model_dump()))
            except BudgetExceeded as e:
                stopped = stopped or str(e)
                ws.decide("system", "synthesis stopped: budget cap", str(e))
                st.open_questions.append("Synthesis stopped at the budget cap: the best-reviewed "
                                         "draft was delivered without a further review round.")
        if reviewed:  # ship the reviewed draft with the fewest blocking issues, not the last
            k = best_reviewed(reviewed)
            draft, rv = reviewed[k]
            st.notes["shipped_draft"] = f"story{k}"
            if rv.verdict != "approve":
                st.notes["unresolved_review"] = [i.model_dump() for i in rv.blocking()]
        elif draft is None:
            draft = fallback_draft(ws)
        with self.llm.scoped(self.synthesis):
            draft = storyliner.Draft(**ws.step("repair", lambda: self._repair(draft)))
        ws.save()
        ws.step("deliver", lambda: deliverables.render(ws, draft))
        return {"stopped": stopped, "draft": draft, "deliverables": st.deliverables,
                # this run's remote tokens (a resumed run counts only what it spent itself)
                "tokens": self.investigate.spent["tokens"] + self.synthesis.spent["tokens"]}
