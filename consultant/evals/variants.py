"""The insight variants on the development set: the current agent, plain Opus and V1-V4
(profiles `agent-v1`..`agent-v4`), then one comparison table. Never the confirmation set.

  $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"
  uv run python -m consultant.evals.variants

Resumable: finished cases are skipped; rerun the same command after any stop. Plain Opus runs
before V1 and V3, so their first sample can reuse its cached interview and answer.
"""

import json
import sys

from consultant.config import models_config
from consultant.evals import baseline, run_system
from consultant.evals.judge import RUBRIC

SPLIT = "dev"
RUNS = [("agent-dev", "agent"), ("opus-dev", None), ("v1-dev", "agent-v1"),
        ("v2-dev", "agent-v2"), ("v3-dev", "agent-v3"), ("v4-dev", "agent-v4")]
LABELS = {"agent-dev": "agent", "opus-dev": "plain Opus", "v1-dev": "V1 think+verify",
          "v2-dev": "V2 no playbooks", "v3-dev": "V3 best-of-3+verify", "v4-dev": "V4 so-what"}


def table(names: list[str]) -> str:
    """Mean score per dimension and overall, one column per run (cases judged so far)."""
    cols = {}
    for n in names:
        rows = [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted((baseline.RESULTS / n).glob("*.json"))]
        cols[n] = {k: sum(r["scores"][k] for r in rows) / len(rows) if rows else None
                   for k in RUBRIC} | {
            "overall": sum(r["overall"] for r in rows) / len(rows) if rows else None,
            "cases": len(rows)}
    fmt = lambda v: "–" if v is None else f"{v:.2f}"  # noqa: E731
    out = ["| | " + " | ".join(LABELS.get(n, n) for n in names) + " |",
           "|---" * (len(names) + 1) + "|"]
    out += [f"| {k} | " + " | ".join(fmt(cols[n][k]) for n in names) + " |"
            for k in [*RUBRIC, "overall"]]
    out.append("| cases | " + " | ".join(str(cols[n]["cases"]) for n in names) + " |")
    return "\n".join(out)


def main() -> None:
    if "opus" not in models_config()["roles"]["baseline"]["model"]:
        sys.exit("set CONSULTANT_MODELS_FILE=models.claude-opus-agent.yaml (plain Opus baseline)")
    for name, prof in RUNS:
        print(f"== {name}", flush=True)
        s = (run_system.run_cases(SPLIT, None, name, prof) if prof else
             baseline.run(SPLIT, name=name))
        if s.get("done", s.get("cases_done")) < s.get("total", s.get("cases_total")):
            print(f"{name} stopped before the end: rerun the same command to resume")
            break
    print(table([n for n, _ in RUNS]))


if __name__ == "__main__":
    main()
