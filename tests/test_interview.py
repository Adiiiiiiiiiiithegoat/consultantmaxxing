"""Case-mode interview rule (offline): no repeated questions. All wording here is synthetic;
the rule was checked against the casebook's real train interviews locally (PROGRESS.md)."""

from consultant.agents import interview as I


def test_repeats():
    asked = ["What is the client's budget and appetite for investment?"]
    assert I.repeats("What budget and investment appetite does the client have?", asked)
    assert not I.repeats("How do our prices compare with rivals?", asked)
    assert not I.repeats("anything", [])


def test_repeat_rule_holds_on_real_casebook_interviews():
    # Train split only, and not the 12 eval cases (the first 12 in train order), so the cases
    # the system is scored on played no part in setting these rules. Skips without local data.
    import pytest

    from consultant.knowledge.extract import load_cases
    try:
        held = load_cases("train")[12:]
    except FileNotFoundError:
        held = []
    if len(held) < 10:
        pytest.skip("extracted train cases not available")
    turns = [t["content"] for c in held for t in c.transcript if t["role"] == "candidate"]
    rep = sum(I.repeats(q, [t["content"] for t in c.transcript[:i] if t["role"] == "candidate"])
              for c in held for i, t in enumerate(c.transcript) if t["role"] == "candidate"
              for q in [t["content"]])
    assert rep <= 0.01 * len(turns)                                           # 1 of 291
