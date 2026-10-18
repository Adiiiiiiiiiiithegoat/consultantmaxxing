"""Deliverable validator: every number in the memo/storyline must appear in evidence the same
argument or slide cites (a fact's value/quote/claim, an analysis output, an assumption), or
in the client's own question, and a number taken from a fact must be for the period the
claim states. The answer must commit. Every slide needs an action title."""

import re

from consultant.agents.storyliner import Draft
from consultant.deliverables.model_xlsx import _flatten
from consultant.research.extract import PERIOD, numbers_in, period_key

_NUM = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?![\w])")
_REFS = re.compile(r"\b[FAS]\d+\b")
# fiscal-year labels (FY24, FY'24, FY2023-24, FY22‑23) name a period; they aren't data
_FY = re.compile(r"\bFY\s*['’]?\d{2,4}(?:\s*[-–—‑‐/]\s*\d{2,4})?\b", re.I)
# the day in a date ("March 31, 2025", "31st March", "Mar 31") is not data either; month
# names must be capitalised so the verb "may" isn't one
_MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
_DATE = re.compile(rf"\b{_MON}\s+\d{{1,2}}(?:st|nd|rd|th)?\b(?![.,]\d)"
                   rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}(?![a-z])")
GENERIC_TITLES = {"overview", "introduction", "background", "summary", "analysis",
                  "recommendation", "recommendations", "next steps", "agenda", "appendix"}


def ref_numbers(ws, refs: list[str]) -> list[float]:
    eid = ws.state.engagement_id
    facts = {f"F{f.id}": f for f in ws.facts.facts(eid)}
    assumptions = {f"S{a.id}": a for a in ws.facts.assumptions(eid)}
    analyses = {f"A{a.id[1:]}": a for a in ws.state.analyses}
    pool: list[float] = []
    for r in refs:
        r = r.strip()
        if r in facts:
            f = facts[r]
            pool += ([f.value] if f.value is not None else []) + numbers_in(f.quote) + \
                numbers_in(f.claim) + numbers_in(f.header)
        elif r in assumptions:
            pool.append(assumptions[r].value)
        elif r in analyses and analyses[r].ok:
            pool += list(_flatten(analyses[r].result).values())
    return pool


def _matches(shown: str, pool: list[float]) -> bool:
    d = float(shown.replace(",", ""))
    decimals = len(shown.split(".")[1]) if "." in shown else 0
    half = 0.5 * 10 ** -decimals + 1e-9
    digits = shown.replace(",", "").split(".")[0].lstrip("0")
    zeros = len(digits) - len(digits.rstrip("0"))
    if not decimals and zeros and len(digits) - zeros >= 2:
        half = 0.5 * 10 ** zeros + 1e-9  # display rounding: 42,500 for 42,525 (2+ sig. figs)
    for v in pool:
        for cand in (v, v * 100, v / 100):           # 0.158 shown as 15.8%, and the reverse
            if abs(d - cand) <= half or (cand and abs(d - cand) / abs(cand) <= 0.005):
                return True
    return False


def _strip_enumeration(text: str) -> str:
    """Remove list markers only when they count 1, 2, 3... so a real '2.' isn't skipped."""
    out, expected, last = [], 1, 0
    for m in re.finditer(r"(?:^|(?<=\s))\(?(\d{1,2})[.)]\s+(?=[A-Za-z])", text):
        if int(m.group(1)) == expected:
            out.append(text[last:m.start()])
            last, expected = m.end(), expected + 1
    return "".join(out) + text[last:]


def _not_data(text: str) -> str:
    """Evidence ids, fiscal-year labels and dates out: the numbers left are claims."""
    return _DATE.sub(" ", _FY.sub(" ", _REFS.sub(" ", text)))


def unsupported_numbers(text: str, pool: list[float]) -> list[str]:
    text = _strip_enumeration(_not_data(text))
    out = []
    for m in _NUM.finditer(text):
        s = m.group(1)
        if re.fullmatch(r"(19|20)\d{2}", s):        # years
            continue
        if not _matches(s, pool):
            out.append(s)
    return out


# The answer must commit. ponytail: phrase patterns catch the usual deferrals ("cannot
# conclusively recommend", "collect data before deciding", an answer that is only a data
# request); a paraphrase can slip through: the partner's non_sequitur check is the backstop.
_DEFERRAL = re.compile(
    r"\b(?:cannot|can ?not|can't|unable to|not possible to|too early to)\b[^.]{0,60}?"
    r"\b(?:recommend|conclude|decide|determine|commit)"
    r"|\b(?:before|until)\b[^.]{0,50}?\b(?:decid|recommend|commit|choos)"
    r"|^\W*(?:we recommend that |the client should |recommendation: )?(?:first )?"
    r"(?:collect|gather|obtain|conduct|commission)\b[^.]{0,80}?\b(?:data|analysis|study|"
    r"research|information)\b[^.]*\.?\s*$", re.I)


# A fiscal period the question names (FY24, FY2024-25, 2024-25): a claim stating no period
# reads as that one. ponytail: bare years are left out, a case's "since 2019" isn't a period.
_FISCAL = re.compile(r"\bFY\s*['’]?\d{2,4}(?:\s*[-–—‑‐/]\s*\d{2,4})?\b"
                     r"|\b(?:19|20)\d{2}\s*[-–—‑‐/]\s*\d{2}\b", re.I)
# Sub-year periods. Month names are not used: "Mar 2024" often labels a full fiscal year.
_SUB_YEAR = re.compile(r"\bQ[1-4]\b|\bH[12]\b|quarter|\b\d+M\b|\bmonths?\b", re.I)


def _segments(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.;!?])\s+", text) if s.strip()]


def question_periods(question: str) -> set[str]:
    return {period_key(m.group()) for m in _FISCAL.finditer(question)}


def period_mismatches(ws, segments: list[str], refs: list[str],
                      implied: set[str] = frozenset()) -> list[tuple[str, str]]:
    """(number, why) for numbers whose cited fact is for another period than the claim states
    (e.g. a Jul 2026 quarterly margin cited for FY24). Only facts whose own value is the
    number count (a number elsewhere in a table-row quote has no known column). A claim with
    no stated period reads as `implied` (the question's fiscal periods): a figure from another
    year must say so ('latest available: Q4 FY26'); there only the year is compared and facts
    of unknown period pass. Client-interview facts carry no period and are skipped.
    A sentence also carries the periods named in the one before it ("Between the March 2025
    and March 2026 quarters ... Over the same period X grew from 7,400 to 14,400 in Q4 FY26"):
    real-smoke-eternal-v2 lost a correct year-ago figure that way.
    ponytail: one sentence back only; a longer run of context isn't followed."""
    facts = {f"F{f.id}": f for f in ws.facts.facts(ws.state.engagement_id)}
    cited = [facts[r.strip()] for r in refs if r.strip() in facts
             and facts[r.strip()].value is not None]
    out, prev = [], ""
    for seg in segments:
        context, prev = f"{prev} {seg}", seg
        stated = {period_key(m.group()) for m in PERIOD.finditer(context)}
        silent = not stated
        stated = stated or set(implied)
        if not stated or not cited:
            continue
        annual = not silent and not _SUB_YEAR.search(context)

        def fits(f, stated=stated, annual=annual, silent=silent) -> bool:
            key = period_key(f.period or "")
            if not key.isdigit():
                return silent or not f.source_url.startswith("http")
            return key in stated and not (annual and _SUB_YEAR.search(f.period))
        for m in _NUM.finditer(_not_data(seg)):
            n = m.group(1)
            hits = [f for f in cited if _matches(n, [f.value])]
            if hits and not any(fits(f) for f in hits) and not re.fullmatch(r"(19|20)\d{2}", n):
                out.append((n, ", ".join(f"F{f.id} is for '{f.period or 'no stated period'}'"
                                         for f in hits)
                            + (f", the claim states no period, so it reads as the question's "
                               f"{'/'.join(sorted(stated))}: state the evidence's period"
                               if silent else
                               f", the claim is for {'/'.join(sorted(stated))}"
                               + ("" if not annual else " (full year)"))))
    return out


def defers(answer: str) -> bool:
    """True if the answer postpones the decision instead of recommending something."""
    return bool(_DEFERRAL.search(answer.strip()))


def validate_draft(ws, d: Draft) -> list[dict]:
    question = ws.state.problem_statement + " " + str(ws.state.scope.get("restated_question", ""))
    context = numbers_in(question)
    implied = question_periods(question)
    all_refs = sorted({r for a in d.arguments for r in a.refs} | {r for s in d.slides
                                                                  for r in s.refs}
                      | set(d.key_evidence))
    every = ref_numbers(ws, all_refs) + context
    issues = []

    def check(where: str, text: str, refs: list[str], pool=None, segs=None):
        bad = unsupported_numbers(text, pool if pool is not None else
                                  ref_numbers(ws, refs) + context)
        if bad:
            issues.append({"where": where, "kind": "unsupported_number", "numbers": bad,
                           "detail": f"{', '.join(bad)} not found in cited evidence {refs}"})
        if wrong := period_mismatches(ws, segs if segs is not None else _segments(text), refs,
                                      implied):
            issues.append({"where": where, "kind": "period_mismatch",
                           "numbers": [n for n, _ in wrong],
                           "detail": "; ".join(f"{n}: {why}" for n, why in wrong)})
    check("answer", d.answer, all_refs, every)
    if defers(d.answer):
        issues.append({"where": "answer", "kind": "deferred_answer",
                       "detail": "the answer defers the decision (e.g. 'collect data before "
                                 "deciding'); commit to the best-supported recommendation and "
                                 "move data collection to the next steps"})
    check("confidence reason", d.confidence_reason, all_refs, every)
    check("would change", " ".join(d.would_change), all_refs, every, d.would_change)
    for i, a in enumerate(d.arguments, 1):
        check(f"argument {i}", f"{a.title} {a.text}", a.refs)
    for i, s in enumerate(d.slides, 1):
        check(f"slide {i}", " ".join([s.action_title, *s.points]), s.refs, None,
              [s.action_title, *s.points])
        t = s.action_title.strip()
        if len(t.split()) < 4 or t.lower().strip(" .:") in GENERIC_TITLES:
            issues.append({"where": f"slide {i}", "kind": "no_action_title",
                           "detail": f"'{t}' is a topic, not an insight"})
    for name, items in (("risks", d.risks), ("next steps", d.next_steps)):
        check(name, " ".join(items), all_refs, every, items)
    unknown = [r for r in all_refs if not ref_numbers(ws, [r]) and not _known(ws, r)]
    if unknown:
        issues.append({"where": "refs", "kind": "unknown_ref", "detail": f"unknown {unknown}"})
    return issues


def missing_formulas(ws) -> list[str]:
    """An analysis that derives figures from inputs (reads FACTS[...] / ASSUMPTIONS[...] and
    outputs a number that isn't an input) must give at least one live formula for model.xlsx.
    Case-mode client replies have no numeric value to reference, so scripts over them only
    are exempt."""
    inputs = list(ws.input_values().values())
    out = []
    for a in ws.state.analyses:
        code = ws.dir / a.dir / "code.py"
        if not a.ok or a.formulas or not code.exists():
            continue
        if not re.search(r"\b(?:FACTS|ASSUMPTIONS)\[", code.read_text(encoding="utf-8")):
            continue
        if any(all(abs(v - x) > 1e-9 * max(1, abs(x)) for x in inputs)
               for v in _flatten(a.result).values()):
            out.append(f"{a.id}: derives figures from inputs but has no live formula; give "
                       "the derived figures (margins, growth, bridge steps) as formulas")
    return out


def _known(ws, ref: str) -> bool:
    eid = ws.state.engagement_id
    return (ref.startswith("F") and ws.facts.get(int(ref[1:])) is not None) or \
        (ref.startswith("A") and any(a.id == ref for a in ws.state.analyses)) or \
        (ref.startswith("S") and any(a.id == int(ref[1:]) for a in ws.facts.assumptions(eid)))
