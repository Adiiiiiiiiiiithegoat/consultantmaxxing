"""Confirmation, once: the default agent and plain Opus on the 10 confirmation cases
(data/derived/cases/dev_split.json), same judge, then three agent vs plain Opus tables:
confirmation 10, development 15 + confirmation 10, all 40 unseen cases (adding the test split's
agent-test and baseline-opus-test). Nothing is tuned after this.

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

SPLIT = "confirm"
RUNS = [("agent-confirm", "agent"), ("opus-confirm", None)]
CONFIRM = ("agent-confirm", "opus-confirm")
DEV = ("agent-dev", "opus-dev")
TEST = ("agent-test", "baseline-opus-test")
TABLES = [("Confirmation 10", 10, [CONFIRM]),
          ("Development 15 + confirmation 10", 25, [DEV, CONFIRM]),
          ("All 40 unseen cases", 40, [DEV, CONFIRM, TEST])]
NOTE = ("Note: the playbooks were mined from the train split, which holds the development and "
        "confirmation cases; only the test split is held out from them.")


def paired(runs: list[tuple[str, str]], n: int) -> list[tuple[dict, dict]]:
    """(agent row, plain Opus row) per case; stops unless exactly n cases are in both runs."""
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


def table(title: str, n: int, runs: list[tuple[str, str]]) -> str:
    """Mean per dimension and overall, and how many cases each side scored higher on."""
    pairs = paired(runs, n)
    out = [f"### {title}", "| | agent | plain Opus | agent wins | Opus wins | ties |",
           "|---" * 6 + "|"]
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
    ids = json.loads((CASES / "dev_split.json").read_text(encoding="utf-8"))["confirm"]
    if sorted(c.id for c in load_cases(SPLIT)) != sorted(ids):
        sys.exit(f"data/derived/cases/{SPLIT}/ does not match dev_split.json")
    paired([DEV, TEST], 30)  # the earlier runs the tables need, before any calls are spent
    for name, prof in RUNS:
        print(f"== {name}", flush=True)
        s = (run_system.run_cases(SPLIT, None, name, prof) if prof else
             baseline.run(SPLIT, name=name))
        if s.get("done", s.get("cases_done")) < s.get("total", s.get("cases_total")):
            sys.exit(f"{name} stopped before the end: rerun the same command to resume")
    print("\n\n".join(table(*t) for t in TABLES) + "\n\n" + NOTE)


if __name__ == "__main__":
    main()
