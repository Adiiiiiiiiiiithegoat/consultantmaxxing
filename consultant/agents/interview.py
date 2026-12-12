"""Case-mode interview rule, deterministic: a question already asked (or close to it) is not
asked again (checked against the casebook's train interviews, see PROGRESS.md)."""

import re

_STOP = set("the a an of and or to in on for is are what how does do its it with by vs be at "
            "from this that which their as was were has have did can will would per any our "
            "we you your i me my there these those about into than then".split())


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP and len(w) > 2}


def repeats(question: str, asked: list[str], threshold: float = 0.35) -> bool:
    """True if `question` is (close to) one already asked: content-word overlap (Jaccard) >=
    threshold. 0.35 flags 1 of 291 real candidate turns (train interviews outside the eval
    cases) and 9 of the 72 questions of the first Claude run."""
    q = _words(question)
    return bool(q) and any(len(q & (a := _words(x))) / len(q | a) >= threshold for x in asked)
