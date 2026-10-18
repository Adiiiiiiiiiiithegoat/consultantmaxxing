"""Claude research backend (research_backend: claude) and the validator's date / previous-
sentence fixes, offline: recorded CLI streams and fake pages. All page content is fictional."""

import json
from contextlib import contextmanager

import pytest

from consultant.agents.research_associate import ResearchAssociate
from consultant.config import load_yaml, profile
from consultant.deliverables.validate import unsupported_numbers, validate_draft
from consultant.llm import LLM, LLMError, QuotaExhausted
from consultant.llm import claude_cli as cc
from consultant.research.claude_web import WebFact, WebFacts, web_facts
from consultant.research.credibility import classify
from consultant.research.fact_store import Fact, FactStore
from consultant.research.web import Page
from consultant.tracing import Budget, Tracer
from consultant.workspace import Workspace
from tests.test_claude_cli import CFG, FIX, MSG, Runner
from tests.test_periods_sources import _draft

PDF = "https://ir.acme.example/investor-relations/shareholders_letter_q4fy25.pdf"
INDEX = "https://ir.acme.example/investor-relations"
NEWS = "https://www.livemint.com/companies/acme-q4.html"
LETTER = ("Shareholders' letter, quarter ended March 31, 2025 (Q4FY25). Consolidated results. "
          "Revenue from operations grew to Rs 1,250 crore in Q4FY25. "
          "We opened 300 new stores this quarter, taking the network to 1,301.")
REVENUE = "Revenue from operations grew to Rs 1,250 crore in Q4FY25."
STORES = "We opened 300 new stores this quarter, taking the network to 1,301."


def fact(quote, value, url=PDF, period="Q4 FY25", basis="consolidated", published=""):
    return WebFact(claim=quote, metric="m", value=value, unit="crore", entity="Acme",
                   period=period, basis=basis, quote=quote, url=url, published=published)


class FakeWeb:
    def __init__(self, pages):
        self.pages, self.fetched, self.searched = pages, [], []

    def fetch(self, url, fresh=False, budget=None):
        self.fetched.append(url)
        if url not in self.pages:
            return Page(url, "", "", error="HTTPStatusError('403 Forbidden')")
        title, text, date = self.pages[url]
        return Page(url, title, text, date=date, content_type="pdf")

    def search(self, query, max_results=8, budget=None):
        self.searched.append(query)
        return []


class FakeLLM:
    """Claude's web call returns `found` (or raises `fail`); the DDG path and the brief are
    answered with nothing, so only the backend's facts reach the store."""

    def __init__(self, found=(), fail=None, roles=("web_researcher",)):
        self.found, self.fail, self.calls, self.tracer = list(found), fail, [], None
        self.cfg = {"roles": dict.fromkeys(roles, {})}

    @contextmanager
    def scoped(self, budget):
        yield

    def structured(self, role, msgs, schema, **kw):
        self.calls.append((role, schema.__name__, kw))
        if schema is WebFacts:
            if self.fail:
                raise self.fail
            return WebFacts(facts=self.found)
        return {"SearchPlan": lambda: schema(queries=["acme revenue", "acme results"]),
                "GapCheck": lambda: schema(answered=False, missing="", next_query=None),
                "Brief": lambda: schema(answer="none", value=None, unit="", period="",
                                        fact_ids=[], confidence="low", gaps="")}[
            schema.__name__]()


# ---- the CLI call -----------------------------------------------------------------------
def test_web_command_enables_only_websearch_and_webfetch():
    cmd = cc.command("sonnet", "s.txt", binary="claude", tools=cc.WEB_TOOLS)
    assert cmd[cmd.index("--tools") + 1] == "WebSearch,WebFetch"
    assert cmd[cmd.index("--allowedTools") + 1] == "WebSearch,WebFetch"  # no prompt to answer
    assert "--setting-sources" in cmd and "--strict-mcp-config" in cmd
    plain = cc.command("sonnet", "s.txt", binary="claude")
    assert plain[plain.index("--tools") + 1] == "" and "--allowedTools" not in plain


def reply_stream(text: str) -> str:
    """The recorded Haiku stream with its reply swapped (as json_reply.jsonl was made)."""
    lines = []
    for line in (FIX / "ok_haiku.jsonl").read_text(encoding="utf-8").splitlines():
        e = json.loads(line)
        if e.get("type") == "result":
            e["result"] = text
        lines.append(json.dumps(e))
    return "\n".join(lines)


def test_web_call_strips_the_key_charges_web_tokens_and_never_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-never")
    out = json.dumps({"facts": [fact(REVENUE, 1250).model_dump()]})
    calls = []

    def runner(cmd, prompt, env, cwd):
        calls.append((cmd, env))
        return 0, reply_stream(out), ""
    llm = LLM(CFG, cache_dir=tmp_path / "c", tracer=Tracer("t", root=tmp_path),
              cli_runner=runner, sleep=lambda s: None)
    budget = Budget({"tokens": 100, "calls": 5})        # a web call would blow a token cap
    with llm.scoped(budget):
        got = llm.structured("r", MSG, WebFacts, web=True)
    assert got.facts[0].url == PDF
    cmd, env = calls[0]
    assert cmd[cmd.index("--tools") + 1] == cc.WEB_TOOLS and "ANTHROPIC_API_KEY" not in env
    assert budget.spent["web_tokens"] == 764 and budget.spent["tokens"] == 0
    assert llm.tracer.events("llm")[0]["web"] is True
    llm.complete("r", MSG)                               # a plain call is a different key
    assert calls[-1][0][calls[-1][0].index("--tools") + 1] == ""

    slept = []
    limited = LLM(CFG, cache_dir=tmp_path / "c2", cli_runner=Runner(
        "usage_limit_SYNTHETIC.jsonl"), sleep=slept.append)
    with pytest.raises(QuotaExhausted):
        limited.complete("r", MSG, web=True)
    assert slept == []                                   # falls back at once, no 20-min wait


def test_web_tools_need_the_claude_cli_provider(tmp_path):
    cfg = {"providers": {"groq": {"base_url": "http://x/v1", "api_key": "k"}},
           "models": {"groq/m": {}}, "roles": {"r": {"model": "groq/m"}}}
    with pytest.raises(LLMError, match="claude_cli"):
        LLM(cfg, cache_dir=tmp_path).complete("r", MSG, web=True)


# ---- facts: our own copy decides --------------------------------------------------------
def test_web_facts_are_checked_against_our_own_copy_of_the_document():
    web = FakeWeb({PDF: ("Acme shareholders' letter", LETTER, None),
                   NEWS: ("Acme Q4 results", "Acme said revenue was Rs 1,250 crore in the "
                          "quarter, it said on Tuesday.", "2026-04-28")})
    found = [fact(REVENUE, 1250, published="2025-05-02"),          # kept, Claude's date used
             fact(STORES, 1301, period="Q4 FY25", basis="standalone"),  # basis not stated
             fact("Revenue from operations was Rs 1,250 crore", 1250),   # paraphrase: rejected
             fact(REVENUE, 1300),                                        # value not in quote
             fact("Acme grew revenue strongly this year.", None, url=INDEX),  # 403 here
             fact("Acme said revenue was Rs 1,250 crore in the quarter", 1250, url=NEWS,
                  period="Q4 FY25", basis="")]                           # period from source
    kept, rejected = web_facts(FakeLLM(found), web, "Acme revenue Q4 FY25")
    assert rejected == 3 and web.fetched.count(PDF) == 1                # one fetch per document
    (p1, revenue), (_, stores), (_, news) = kept
    assert p1.date == "2025-05-02" and revenue.period == "Q4 FY25"
    assert revenue.basis == "consolidated" and stores.basis == ""       # "standalone" not on it
    assert news.period == "unknown"   # April 2026 article, FY25 never named: not the question's


def test_a_table_row_quoted_without_cell_bars_is_anchored_to_our_copy():
    # smoke test 2026-10-18: WebFetch dropped the bars; the row was on the page all along
    row = "| Revenue from operations | 1,200.50 | 1,100.25 | 9.11 |"
    web = FakeWeb({PDF: ("Directors' report", f"| Particulars | 2024-25 | 2023-24 | Growth |"
                                              f"\n{row}\n| EBITDA | 300 | 280 | 7.1 |", None)})
    found = [fact("Revenue from operations 1,200.50 1,100.25 9.11", 1200.50, period="FY2024-25"),
             fact("Revenue from operations 1,200.50 9.11", 1200.50)]     # not a real row
    kept, rejected = web_facts(FakeLLM(found), web, "q")
    [(_, f)] = kept
    assert rejected == 1 and f.quote == row
    assert (f.value, f.period) == (1200.50, "FY2024-25")   # the growth column shifted no year


def test_a_date_claude_reports_on_or_after_today_is_dropped():
    web = FakeWeb({PDF: ("letter", LETTER, None)})
    [(page, _)] = web_facts(FakeLLM([fact(REVENUE, 1250, published="2999-01-01")]), web, "q")[0]
    assert page.date is None


def test_backend_stores_company_documents_as_filings_without_searching(tmp_path):
    store = FactStore(tmp_path / "f.sqlite")
    web = FakeWeb({PDF: ("Acme shareholders' letter", LETTER, None)})
    llm = FakeLLM([fact(REVENUE, 1250, published="2025-05-02")])
    res = ResearchAssociate(llm, web, store, "e", backend="claude",
                            allow_estimate=False).research("Acme revenue")
    [f] = res.facts
    assert f.source_type == "filing" and f.source_url == PDF and f.source_date == "2025-05-02"
    assert store.get(f.id).quote == REVENUE and web.searched == []
    assert ("web_researcher", "WebFacts", {"web": True, "retries": 1}) in llm.calls


@pytest.mark.parametrize("llm", [FakeLLM(fail=QuotaExhausted("usage limit")),
                                 FakeLLM(fail=LLMError("CLI crashed")),
                                 FakeLLM([fact("not on the page at all", None)]),
                                 FakeLLM(roles=())])        # a models file with no such role
def test_backend_falls_back_to_duckduckgo(tmp_path, llm):
    web = FakeWeb({PDF: ("letter", LETTER, None)})
    ResearchAssociate(llm, web, FactStore(tmp_path / "f.sqlite"), "e",
                      backend="claude", allow_estimate=False).research("Acme revenue")
    assert web.searched == ["acme revenue", "acme results"]


def test_backend_is_config_selectable_with_claude_default_for_real_mode():
    assert profile("agent-real")["research_backend"] == "claude"
    assert "research_backend" not in profile("agent")               # case mode: DuckDuckGo
    assert load_yaml("models.claude.yaml")["roles"]["web_researcher"]["model"].startswith(
        "claude_cli/")
    with pytest.raises(ValueError):
        ResearchAssociate(FakeLLM(), FakeWeb({}), None, "e", backend="google")


# ---- validator false flags --------------------------------------------------------------
def test_the_day_in_a_date_is_not_a_figure():
    for text in ("As of March 31, 2025 the network had 1,007 stores.",
                 "As of 31st March 2025 the network had 1,007 stores.",
                 "On 31 March the network had 1,007 stores; by Mar 31 it had 1,007."):
        assert unsupported_numbers(text, [1007]) == []
    assert unsupported_numbers("Sales may 31 times", []) == ["31"]   # the verb isn't a month
    assert unsupported_numbers("In March 31.5% of orders were late.", []) == ["31.5"]


def test_a_period_named_in_the_previous_sentence_carries_over(tmp_path):
    ws = Workspace.create("e1", root=tmp_path, mode="real",
                          problem_statement="Should Acme keep expanding, given FY2024-25?")

    def ref(value, period):
        return f"F{ws.facts.add(Fact(engagement_id='e1', claim='order value', value=value, unit='crore', period=period, quote=f'order value Rs {value:,} crore', source_url=NEWS, source_type='press', credibility=4))}"  # noqa: E501
    old, new = ref(7400, "Q4 FY25"), ref(14400, "Q4 FY26")
    text = ("Between the March 2025 quarter and the March 2026 quarter stores grew. Over the "
            "same period order value grew from 7,400 crore to 14,400 crore in Q4 FY26.")
    flags = [i for i in validate_draft(ws, _draft(text, old)) + validate_draft(ws, _draft(
        text, new)) if i["kind"] == "period_mismatch"]
    assert flags == []
    alone = "Order value grew from 7,400 crore to 14,400 crore in Q4 FY26."   # no carry-over
    assert any(i["kind"] == "period_mismatch" for i in validate_draft(ws, _draft(alone, old)))


def test_real_report_counts_sources_basis_and_removed_figures(tmp_path):
    from consultant.evals.real_report import summary
    ws = Workspace.create("r1", root=tmp_path, mode="real", problem_statement="q")
    for url, basis in ((PDF, "consolidated"), (NEWS, ""), ("https://blog.example.org/x", "")):
        ws.facts.add(Fact(engagement_id="r1", claim="c", value=1, quote=REVENUE, source_url=url,
                          basis=basis, source_type=classify(url), credibility=3))
    ws.state.notes["unverified_removed"] = ["9 in risks (not in the evidence it cites)"]
    ws.save()
    (tmp_path / "r1" / "deliverables").mkdir()
    (tmp_path / "r1" / "deliverables" / "storyline.json").write_text('{"refs": ["F1", "F2"]}')
    s = summary("r1", root=tmp_path)
    assert (s["facts"], s["company/filing"], s["press"], s["other"]) == (3, 1, 1, 1)
    assert (s["consolidated"], s["cited from company/filing"], s["cited from press"]) == (1, 1, 1)
    assert s["removed as unverified"] == 1 and s["validation passed"] is None


def test_indian_news_and_aggregator_sites_are_classified():
    # real-smoke reruns, 2026-10-18: these counted as 'other' and the report showed press = 0
    from consultant.evals.real_report import kind
    for url in ("https://inc42.com/buzz/blinkit-dark-stores/", "https://www.medianama.com/x",
                "https://entrackr.com/2025/05/zomato-q4/", "https://www.businesstoday.in/m/x",
                "https://www.cnbctv18.com/business/x.htm", "https://yourstory.com/2025/x"):
        assert (classify(url), kind(url)) == ("press", "press"), url
    for url in ("https://finance.yahoo.com/quote/ZOMATO.NS/", "https://upstox.com/news/x",
                "https://stockgro.club/blogs/x", "https://groww.in/stocks/x",
                "https://www.screener.in/company/ASIANPAINT/"):
        assert (classify(url), kind(url)) == ("aggregator", "aggregator"), url
    for url in ("https://www.bseindia.com/xml-data/corpfiling/AttachLive/x.pdf",
                "https://www.asianpaints.com/investors/annual-report.pdf", "https://sebi.gov.in/x"):
        assert kind(url) == "company/filing", url
    for url in ("https://blog.example.org/x", "https://mckinsey.com/x", "https://acme.example/"):
        assert kind(url) == "other", url
    assert classify("https://notinc42.com/x") == "trade"  # suffix match, not substring


def test_web_prompts_name_the_indian_primary_sources():
    from consultant.agents.research_associate import PLAN_SYS
    from consultant.research.claude_web import WEB_SYS
    for s in ("investor-relations page", "bseindia.com", "nseindia.com", "shareholders' letter"):
        assert s in WEB_SYS
    assert "BSE/NSE" in PLAN_SYS
