"""Write-up only: rerun a finished eval's write-up under another profile on the SAME saved
investigations, then judge it. Isolates a write-up change (e.g. `concise`) from run-to-run
noise in the investigation, which a fresh run can't (research fetches differ, the cache
misses, and the agent finds different things).

  $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"
  uv run python -m consultant.evals.rewrite agent-clean-dev concise-rw-dev agent-concise

Copies each case's workspace from engagements/<source>/ (not its deliverables), drops the
write-up steps, sets the profile, and runs the usual case runner: the agent's saved final
answer, interview and verification are reused, so only the write-up, repair and judge call
an LLM. Resumable: finished cases are skipped.
"""

import json
import shutil
import sys
from pathlib import Path

from consultant.config import ROOT
from consultant.evals import run_system
from consultant.knowledge.extract import load_cases
from consultant.llm import LLM, QuotaExhausted
from consultant.tracing import Tracer
from consultant.workspace import Workspace

WRITE_UP = ("story0", "story1", "review0", "review1", "repair", "deliver",
            "shipped_draft", "unresolved_review", "unverified_removed")


def prepare(src: Path, dst_root: Path, profile: str) -> Workspace:
    """A copy of a finished engagement with its write-up removed, under `profile`."""
    dst = dst_root / src.name
    if not (dst / "workspace.json").exists():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("deliverables"),
                        dirs_exist_ok=True)
        ws = Workspace.load(src.name, dst_root)
        st = ws.state
        assert "agent_final" in st.notes, f"{src.name}: no saved investigation"
        st.steps_done = [s for s in st.steps_done if s not in WRITE_UP]
        for k in WRITE_UP:
            st.notes.pop(k, None)
        st.deliverables, st.profile = {}, profile
        ws.save()
    return Workspace.load(src.name, dst_root)


def main(source: str, name: str, profile: str) -> dict:
    from consultant.research.web import Web
    out = run_system.RESULTS / name
    out.mkdir(parents=True, exist_ok=True)
    tracer = Tracer(run_id=f"eval-{name}")
    llm, web = LLM(tracer=tracer), Web(tracer=tracer)
    ids = [p.stem for p in sorted((run_system.RESULTS / source).glob("*.json"))]
    cases = {c.id: c for split in ("train", "dev") for c in load_cases(split)}
    for cid in ids:
        if (out / f"{cid}.json").exists():
            continue
        prepare(ROOT / "engagements" / source / f"case-{cid}", ROOT / "engagements" / name,
                profile)
        try:
            row = run_system.run_case(llm, cases[cid], ROOT / "engagements" / name, profile, web)
        except QuotaExhausted as e:
            print(f"quota exhausted at {cid}: {e}; rerun to resume", flush=True)
            break
        (out / f"{cid}.json").write_text(json.dumps(row, indent=1, ensure_ascii=False),
                                         encoding="utf-8")
        print(f"{cid}: {row['overall']:.2f}", flush=True)
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(out.glob("*.json"))]
    return {"name": name, "source": source, "done": len(rows), "total": len(ids),
            "overall": sum(r["overall"] for r in rows) / len(rows) if rows else None}


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:4]), indent=1))
