"""Research backend on Claude's own web tools (budget profile `research_backend: claude`).

One `claude -p` call per research question with only WebSearch and WebFetch (the
claude_cli provider, the subscription, no API key): Claude searches, follows investor-
relations index pages through to the results PDF, shareholder letter or annual report, and
returns facts in the extractor's format plus the document URL and publication date. Nothing
it says is trusted as is: each document is fetched again by our own fetcher and a fact is
kept only if it passes the extractor's checks on that copy (quote verbatim on the page, value
in the quote, period and basis from the source, the fetch-date rule on the date). The
citation verifier re-checks it later like any other fact. Claude failing or out of usage
raises; the research associate then falls back to DuckDuckGo.
"""

import time

from pydantic import BaseModel, Field

from consultant.llm import LLM
from consultant.research.extract import (
    PageFact,
    check_fact,
    collapse_cells,
    near,
    norm,
    quote_in_text,
)
from consultant.research.web import Page, Web, published
from consultant.tracing import Budget, BudgetExceeded

MAX_FACTS = 8


class WebFact(PageFact):
    url: str = Field(description="exact URL of the document the quote is from (the PDF or "
                                 "page itself, never the index page that links to it)")
    published: str = Field(default="", description="the document's publication date as it "
                           "shows it, YYYY-MM-DD; empty if it shows none")


class WebFacts(BaseModel):
    facts: list[WebFact] = Field(max_length=MAX_FACTS)


WEB_SYS = (
    "You are a research associate at a strategy consultancy, with web search and web fetch "
    "tools. Find the figures that answer the research question and return each one as a fact "
    "quoted verbatim from the document it is in.\n"
    "Sources, best first: the company's own results documents (quarterly results release, "
    "shareholders' letter, investor presentation, annual report) or the stock-exchange / "
    "regulator filing; then established business press; anything else only if nothing better "
    "exists. An investor-relations page is usually an index: follow its links to the actual "
    "document (often a PDF) for the right period and quote from that document, with its URL. "
    "Use press only when the company's own document can't be found or read.\n"
    "For a company listed in India, try in order: its investor-relations page (results, "
    "shareholders' letter, investor presentation for the quarter); the results filing on "
    "bseindia.com or nseindia.com (corporate announcements on the results date; the "
    "attached PDF is the document); a search for the shareholders' letter or results PDF by "
    "company, document name and quarter (companies often host these PDFs on a separate "
    "file or CDN domain).\n"
    "When you fetch a page, ask the fetch tool for the passages holding the figures copied "
    "verbatim (exact sentences, or table rows with their header row), never a summary: every "
    "quote is checked character for character against the document at its URL, and a fact "
    "that fails is discarded.\n"
    "Each fact: claim (one sentence); metric (snake_case); value exactly as written in the "
    "quote, without commas (null if not numeric); unit as written (e.g. 'crore', '%'); "
    "entity; period as the DOCUMENT establishes it (headings, table header, 'quarter ended "
    "...', relative wording resolved against its publication date), never taken from the "
    "question, 'unknown' if unclear; basis 'consolidated' or 'standalone' as the document "
    "states it, else empty (prefer consolidated figures unless the question asks for "
    "standalone); quote: one sentence or table row copied exactly, containing the value; "
    "header: the table's header row if the quote is a table row, else empty; url; published."
    f"\nReturn at most {MAX_FACTS} facts: the figure asked for first, then closely related "
    "figures that help answer (the prior period, the components). Return an empty list if "
    "you found nothing reliable. Never estimate.")


def anchor(quote: str, text: str) -> str:
    """WebFetch renders tables without cell bars: a row quoted as 'Revenue from operations
    30,769.48 29,552.65' is '| Revenue from operations | 30,769.48 | 29,552.65 |' in our copy
    (smoke test, 2026-10-18). Use our copy's own line when it matches with the bars dropped,
    so the stored quote is verbatim from the page and the verifier finds it."""
    q = norm(quote.replace("|", " ")).strip(" .")
    if quote_in_text(quote, text) or len(q) < 12:
        return quote
    return next((line.strip() for line in text.splitlines()
                 if "|" in line and q in norm(line.replace("|", " "))), quote)


def web_facts(llm: LLM, web: Web, question: str, context: str = "",
              role: str = "web_researcher",
              budget: Budget | None = None) -> tuple[list[tuple[Page, PageFact]], int]:
    """(kept (page, fact) pairs, number rejected). Raises LLMError / QuotaExhausted when the
    Claude call fails, so the caller can fall back."""
    found = llm.structured(role, [{"role": "system", "content": WEB_SYS},
                                  {"role": "user", "content": f"QUESTION: {question}\n{context}"}],
                           WebFacts, web=True, retries=1).facts
    pages: dict[str, Page] = {}
    kept, rejected = [], 0
    today = time.strftime("%Y%m%d")
    for wf in found:
        if wf.url not in pages:
            try:
                pages[wf.url] = web.fetch(wf.url, budget=budget)
            except BudgetExceeded:
                break
            page = pages[wf.url]
            if not page.date and wf.published:  # ours first; Claude's under the same rule
                page.date = published(Page(wf.url, "", "", date=wf.published), today).date
        page = pages[wf.url]
        text = collapse_cells(page.text)
        fact = PageFact(**wf.model_dump(exclude={"url", "published"}))
        fact.quote = anchor(fact.quote, text)
        checked = None if page.error else check_fact(fact, text, near(text, fact.quote), page)
        if checked is None:
            rejected += 1
            continue
        kept += [(page, f) for f in checked]
    return kept, rejected
