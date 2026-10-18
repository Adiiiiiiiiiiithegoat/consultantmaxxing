"""Baseline: one model, one plain consultant prompt, no tools or playbooks, through the same
simulator and judge. Resumable per case.

Ablation C ("baseline+", `plus=True`): the same agent with every playbook in skills/ in its
system prompt and the analysis sandbox as a third action. No orchestration, research or partner.

Usage: uv run python -m consultant.evals.baseline [n_cases]
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from consultant.agents.analyst import TEMPLATES_DOC
from consultant.analysis import sandbox
from consultant.config import ROOT
from consultant.evals.judge import RUBRIC, Submission, judge
from consultant.evals.simulator import Interviewer
from consultant.knowledge import playbooks
from consultant.knowledge.extract import load_cases
from consultant.knowledge.schema import Case
from consultant.llm import LLM, QuotaExhausted
from consultant.llm.context import clip
from consultant.tracing import Budget, Tracer

RESULTS = ROOT / "eval_results"
MAX_QUESTIONS = 8
MAX_ANALYSES = 4  # baseline+: sandbox runs per case, on top of the questions

BASELINE_SYS = (
    "You are a management consultant solving a case interview. Each turn is one of two "
    "actions. 'ask': say something to the interviewer, i.e. one question to clarify the "
    "problem or request data; if the interviewer asked you something, reply briefly here "
    "and continue. 'final_answer': END the case with your answer to the original problem: "
    "the recommendation first, then the supporting analysis and next steps. You have a "
    "limited number of questions.")

PLUS_SYS = (
    "You are a management consultant solving a case interview. Each turn is one of three "
    "actions. 'ask': say something to the interviewer, i.e. one question to clarify the "
    "problem or request data; if the interviewer asked you something, reply briefly here "
    "and continue. 'analyse': content is a short Python script that assigns a dict of named "
    "results to RESULT; it runs in a sandbox (standard library and the templates below, no "
    "network or files) and you see RESULT next turn; the interviewer never sees it. Do every "
    "calculation this way, never in your head. 'final_answer': END the case with your answer "
    "to the original problem: the recommendation first, then the supporting analysis and "
    "next steps. You have a limited number of questions and analyses.\n\n"
    + TEMPLATES_DOC + "\n\nPLAYBOOKS (the firm's methods):\n\n"
    + "\n\n".join(playbooks.load(f.stem) for f in sorted(playbooks.SKILLS.glob("*.md"))))


def code_version() -> str:
    """Commit the results were produced with; '-dirty' if tracked files differ from it."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                              check=False).stdout.strip()
    head = git("rev-parse", "HEAD") or "unknown"
    return head + ("-dirty" if git("status", "--porcelain", "--untracked-files=no") else "")


class Turn(BaseModel):
    action: Literal["ask", "final_answer"]
    content: str


class PlusTurn(BaseModel):
    action: Literal["ask", "analyse", "final_answer"]
    content: str


def run_case(llm: LLM, case: Case, role: str = "baseline", sandbox_dir: Path | None = None
             ) -> Submission:
    """`sandbox_dir` set = baseline+ (ablation C): playbooks + the analysis sandbox."""
    with llm.scoped(spent := Budget()):  # no caps: counts tokens for the efficiency report
        sub = (_run_plus(llm, case, role, sandbox_dir) if sandbox_dir else
               _run_case(llm, case, role))
    sub.tokens = spent.spent["tokens"]
    return sub


def _run_case(llm: LLM, case: Case, role: str, iv: Interviewer | None = None,
              cache: bool = True) -> Submission:
    """`iv`: run through this interviewer (the agent's first answer, V1/V3); `cache=False`:
    an independent sample, not the cached run with the same prompt."""
    iv = iv or Interviewer(case, llm)
    transcript = [{"role": "interviewer", "content": iv.opening()}]
    final = ""
    for i in range(MAX_QUESTIONS + 1):
        left = MAX_QUESTIONS - i
        convo = "\n".join(f"{t['role'].upper()}: {t['content']}" for t in transcript)
        note = (f"Questions left: {left}." if left else
                "No questions left: give your final answer now (action=final_answer).")
        msgs = [{"role": "system", "content": BASELINE_SYS},
                {"role": "user", "content": f"{clip(convo, 4000)}\n\n{note}"}]
        turn = llm.structured(role, msgs, Turn, **({} if cache else {"cache": False}))
        if turn.action == "final_answer" or not left:
            final = turn.content
            break
        transcript += [{"role": "candidate", "content": turn.content},
                       {"role": "interviewer", "content": iv.ask(turn.content)}]
    return Submission(transcript=transcript, final_answer=final,
                      questions_asked=len(iv.log))


def _run_plus(llm: LLM, case: Case, role: str, workdir: Path) -> Submission:
    """Baseline+ loop. Sandbox runs are shown to the candidate only: the judge's transcript
    holds the interview (efficiency is measured on it) and the runs go in the work record."""
    iv = Interviewer(case, llm)
    seen = [{"role": "interviewer", "content": iv.opening()}]  # what the candidate sees
    runs: list[str] = []
    final = ""
    for _ in range(MAX_QUESTIONS + MAX_ANALYSES + 1):
        left, runs_left = MAX_QUESTIONS - len(iv.log), MAX_ANALYSES - len(runs)
        convo = "\n".join(f"{t['role'].upper()}: {t['content']}" for t in seen)
        note = (f"Questions left: {left}. Analyses left: {runs_left}."
                + ("" if left or runs_left else
                   " Give your final answer now (action=final_answer)."))
        msgs = [{"role": "system", "content": PLUS_SYS},
                {"role": "user", "content": f"{clip(convo, 6000)}\n\n{note}"}]
        turn = llm.structured(role, msgs, PlusTurn)
        if (turn.action == "final_answer" or (turn.action == "ask" and not left)
                or (turn.action == "analyse" and not runs_left)):
            final = turn.content  # an action it has no budget for ends the case, as above
            break
        if turn.action == "ask":
            seen += [{"role": "candidate", "content": turn.content},
                     {"role": "interviewer", "content": iv.ask(turn.content)}]
            continue
        r = sandbox.run(turn.content, workdir, f"analysis_{len(runs) + 1}")
        out = (json.dumps(r.result, default=str)[:2000] if r.ok and r.result else
               f"FAILED: {r.error or 'the script did not set RESULT'}")
        runs.append(f"A{len(runs) + 1}:\n{turn.content}\n-> {out}")
        seen += [{"role": "analysis", "content": turn.content},
                 {"role": "result", "content": out}]
    transcript = [t for t in seen if t["role"] in ("interviewer", "candidate")]
    return Submission(transcript=transcript, final_answer=final, questions_asked=len(iv.log),
                      work=("ANALYSES (sandbox runs):\n" + "\n\n".join(runs)) if runs else "")


def run(split: str = "test", limit: int | None = None, name: str = "baseline",
        plus: bool = False) -> dict:
    """`plus`: baseline+ (ablation C); sandbox runs go to engagements/<name>/<case id>/."""
    out_dir = RESULTS / name
    out_dir.mkdir(parents=True, exist_ok=True)
    llm = LLM(tracer=Tracer(run_id=f"eval-{name}"))
    cases = load_cases(split)[:limit]
    for case in cases:
        path = out_dir / f"{case.id}.json"
        if path.exists():
            continue
        try:
            sub = run_case(llm, case, sandbox_dir=ROOT / "engagements" / name / case.id
                           if plus else None)
            verdict = judge(llm, case, sub)
        except QuotaExhausted as e:
            print(f"quota exhausted at {case.id}: {e}; rerun later to resume", flush=True)
            break
        path.write_text(json.dumps({"case_id": case.id, "case_type": case.case_type,
                                    "code_version": code_version(),
                                    "submission": sub.model_dump(),
                                    "verdict": verdict.model_dump(),
                                    "scores": verdict.scores(), "overall": verdict.overall()},
                                   indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{case.id}: {verdict.overall():.2f} {verdict.scores()}", flush=True)
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out_dir.glob("*.json"))]
    summary = {
        "name": name, "split": split, "cases_done": len(rows), "cases_total": len(cases),
        "code_versions": sorted({r.get("code_version", "unknown") for r in rows}),
        "overall": sum(r["overall"] for r in rows) / len(rows) if rows else None,
        "by_dimension": {k: sum(r["scores"][k] for r in rows) / len(rows) for k in RUBRIC}
        if rows else {},
        "usage": llm.tracer.usage(),
        "cases": {r["case_id"]: r["overall"] for r in rows},
    }
    (RESULTS / f"{name}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


if __name__ == "__main__":
    s = run(limit=int(sys.argv[1]) if len(sys.argv) > 1 else None)
    print(json.dumps({k: v for k, v in s.items() if k != "cases"}, indent=1))
