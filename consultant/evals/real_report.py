"""Side-by-side sourcing report for real-mode engagements: where the facts came from (the
company's own documents vs press), how many state a consolidated / standalone basis, how
many verified, and the figures the repair pass removed as unverified.
Usage: uv run python -m consultant.evals.real_report NAME [NAME ...]"""

import argparse
import json
import re
from collections import Counter

from consultant.config import ROOT
from consultant.research.credibility import classify
from consultant.research.fact_store import FactStore

KINDS = ("company/filing", "press", "aggregator", "other")


def kind(url: str) -> str:
    """Re-classified from the URL, so earlier runs are counted with the current domain lists."""
    t = classify(url)
    return ("company/filing" if t in ("filing", "government") else
            t if t in ("press", "aggregator") else "other")


def summary(name: str, root=ROOT / "engagements") -> dict:
    d = root / name
    ws = json.loads((d / "workspace.json").read_text(encoding="utf-8"))
    facts = [f for f in FactStore(d / "facts.sqlite").facts(ws["engagement_id"])
             if f.source_type != "client"]
    story = d / "deliverables" / "storyline.json"
    cited = set(re.findall(r"\bF(\d+)\b", story.read_text(encoding="utf-8"))) \
        if story.exists() else set()
    val = d / "deliverables" / "validation.json"
    kinds = Counter(kind(f.source_url) for f in facts)
    used = Counter(kind(f.source_url) for f in facts if str(f.id) in cited)
    return {
        "facts": len(facts), **{k: kinds[k] for k in KINDS},
        "verified": sum(bool(f.verified) for f in facts),
        "consolidated": sum(f.basis == "consolidated" for f in facts),
        "standalone": sum(f.basis == "standalone" for f in facts),
        "period unknown": sum(f.period in ("", "unknown") for f in facts),
        "cited in deliverable": sum(used.values()),
        **{f"cited from {k}": used[k] for k in KINDS},
        "removed as unverified": len(ws["notes"].get("unverified_removed") or []),
        "validation passed": json.loads(val.read_text(encoding="utf-8")).get("passed")
        if val.exists() else None,
        "_removed": ws["notes"].get("unverified_removed") or [],
    }


def table(names: list[str]) -> str:
    rows = {n: summary(n) for n in names}
    keys = [k for k in next(iter(rows.values())) if not k.startswith("_")]
    out = ["| | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    out += [f"| {k} | " + " | ".join(str(rows[n][k]) for n in names) + " |" for k in keys]
    for n in names:
        if rows[n]["_removed"]:
            out += ["", f"Removed as unverified in {n}:"] + [f"- {r}" for r in rows[n]["_removed"]]
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="+")
    print(table(ap.parse_args().names))
