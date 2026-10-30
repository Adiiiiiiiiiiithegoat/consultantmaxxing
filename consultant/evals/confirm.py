"""Clean-playbook evaluation, once: the agent with skills_clean/ on all 25 development and
confirmation cases, and plain Opus on the 10 confirmation cases (opus-dev covers the other 15),
same judge. Then agent-clean vs plain Opus on the development 15, the confirmation 10, those 25,
and the 40 held out from their playbooks (adding the test split's agent-test and
baseline-opus-test), and the original agent vs agent-clean on the development 15. Nothing is
tuned after this.

  $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"
  uv run python -m consultant.evals.confirm

Resumable: finished cases are skipped; rerun the same command after any stop.
"""

import json
import sys

from consultant.config import models_config
from consultant.evals import baseline, run_system
from consultant.evals.judge import RUBRIC
from consultant.knowledge.extract import CASES, load_cases

RUNS = [("agent-clean-dev", "dev", "agent-clean"), ("opus-confirm", "confirm", None),
        ("agent-clean-confirm", "confirm", "agent-clean")]
DEV = ("agent-clean-dev", "opus-dev")
CONFIRM = ("agent-clean-confirm", "opus-confirm")
TEST = ("agent-test", "baseline-opus-test")
PLAIN = ("agent-clean", "plain Opus")
TABLES = [("Development 15: agent-clean vs plain Opus", 15, [DEV], PLAIN),
          ("Confirmation 10: agent-clean vs plain Opus", 10, [CONFIRM], PLAIN),
          ("Development + confirmation 25: agent-clean vs plain Opus", 25, [DEV, CONFIRM], PLAIN),
          ("All 40 held out from their playbooks: agent vs plain Opus", 40, [DEV, CONFIRM, TEST],
           ("agent", "plain Opus")),
          ("Development 15: original agent vs agent-clean", 15,
           [("agent-dev", "agent-clean-dev")], ("original agent", "agent-clean"))]
NOTE = ("Notes. The 40 pool two playbook sets: skills_clean/ on the 25, skills/ on the test split "
        "(mined from 43 train cases, none of them test cases). Original vs agent-clean is an upper "
        "bound on the leakage: it also counts the mining cases the clean set lost and the rewrite; "
        "skills_clean/ has few or no cases for the types in these 25.")


def paired(runs: list[tuple[str, str]], n: int) -> list[tuple[dict, dict]]:
    """(first run's row, second run's row) per case; stops unless exactly n cases are in both."""
    pairs = {}
    for a, o in runs:
        ra, ro = ({p.stem: json.loads(p.read_text(encoding="utf-8"))
                   for p in (baseline.RESULTS / r).glob("*.json")} for r in (a, o))
        if ra.keys() != ro.keys():
            sys.exit(f"{a} and {o} hold different cases")
        pairs |= {c: (ra[c], ro[c]) for c in ra}
    if len(pairs) != n:
        sys.exit(f"expected {n} cases in {runs}, found {len(pairs)}")
    return list(pairs.values())


def table(title: str, n: int, runs: list[tuple[str, str]], labels: tuple[str, str]) -> str:
    """Mean per dimension and overall, and how many cases each side scored higher on."""
    pairs = paired(runs, n)
    out = [f"### {title}", f"| | {labels[0]} | {labels[1]} | {labels[0]} wins | {labels[1]} wins "
           "| ties |", "|---" * 6 + "|"]
    for k in [*RUBRIC, "overall"]:
        a, o = zip(*((x["overall"], y["overall"]) if k == "overall" else
                     (x["scores"][k], y["scores"][k]) for x, y in pairs), strict=True)
        won = sum(i > j for i, j in zip(a, o, strict=True))
        lost = sum(i < j for i, j in zip(a, o, strict=True))
        out.append(f"| {k} | {sum(a) / n:.2f} | {sum(o) / n:.2f} | {won} | {lost} "
                   f"| {n - won - lost} |")
    return "\n".join(out)


def main() -> None:
    roles = models_config()["roles"]
    if not all("opus" in roles[r]["model"] for r in ("agent", "baseline", "judge")):
        sys.exit("set CONSULTANT_MODELS_FILE=models.claude-opus-agent.yaml (plain Opus baseline)")
    split = json.loads((CASES / "dev_split.json").read_text(encoding="utf-8"))
    for s in ("dev", "confirm"):
        if sorted(c.id for c in load_cases(s)) != sorted(split[s]):
            sys.exit(f"data/derived/cases/{s}/ does not match dev_split.json")
    paired([("agent-dev", "opus-dev"), TEST], 30)  # the earlier runs, before any calls are spent
    for name, s, prof in RUNS:
        print(f"== {name}", flush=True)
        r = run_system.run_cases(s, None, name, prof) if prof else baseline.run(s, name=name)
        if r.get("done", r.get("cases_done")) < r.get("total", r.get("cases_total")):
            sys.exit(f"{name} stopped before the end: rerun the same command to resume")
    print("\n\n".join(table(*t) for t in TABLES) + "\n\n" + NOTE)


if __name__ == "__main__":
    main()
