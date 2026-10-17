"""Gate 2 follow-ups (real-smoke-eternal): fiscal periods come from the source, never the
question; a figure from another period must say so; primary sources and the consolidated /
standalone basis; live formulas required when an analysis derives figures."""

import json
import sqlite3

from openpyxl import load_workbook

from consultant.agent import Agent
from consultant.agents.storyliner import Argument, Draft, Slide
from consultant.deliverables.validate import validate_draft
from consultant.research.credibility import classify
from consultant.research.extract import PageFact, checked_basis, checked_period, extract_facts
from consultant.research.fact_store import Fact, FactStore
from consultant.research.web import Page
from consultant.workspace import Workspace
from tests.test_agent import AgentLLM, fake_research  # noqa: F401 (fixture)

ET = ("https://economictimes.indiatimes.com/markets/stocks/earnings/eternal-q4-results-cons-"
      "net-profit-spikes-346-yoy-to-rs-174-crore-revenue-soars-196/articleshow/130575834.cms")
STORES = ("216 net new stores were added in the quarter taking the total store count to 2,243 "
          "stores as at the end of the quarter.")
PROFIT = "Eternal reported a consolidated net profit of Rs 174 crore for the quarter."
QUESTION = ("Should Eternal (Zomato) keep expanding Blinkit's dark-store network, given its "
            "FY2024-25 results?")


class Extractor:
    """Returns the facts as the extractor did in real-smoke-eternal: the period copied from
    the question (FY2024-25 -> 'Q4 FY25') although the article is from April 2026."""

    def __init__(self, period, basis="consolidated"):
        self.period, self.basis, self.seen = period, basis, []

    def structured(self, role, msgs, schema):
        self.seen.append(msgs[-1]["content"])
        return schema(facts=[
            PageFact(claim="Blinkit store count 2,243", metric="dark_store_count", value=2243,
                     unit="stores", entity="Blinkit", period=self.period, quote=STORES),
            PageFact(claim="Net profit Rs 174 crore", metric="net_profit", value=174,
                     unit="crore", entity="Eternal", period=self.period, quote=PROFIT,
                     basis=self.basis)])


def et_page(text=f"Eternal Q4 results. {PROFIT} Blinkit grew fast. {STORES}"):
    return Page(url=ET, title="Eternal Q4 results: cons net profit spikes 346% YoY to Rs 174 "
                              "crore", text=text, date="2026-04-28")


def test_eternal_period_comes_from_the_source_not_the_question():
    llm = Extractor("Q4 FY25")
    facts, rejected = extract_facts(llm, et_page(), "Blinkit dark store count FY2024-25")
    assert not rejected and [f.period for f in facts] == ["unknown", "unknown"]
    assert "published 2026-04-28" in llm.seen[0]                    # the date reaches the model
    facts, _ = extract_facts(Extractor("Q4 FY26"), et_page(), "Blinkit stores FY2024-25")
    assert [f.period for f in facts] == ["Q4 FY26", "Q4 FY26"]       # resolved from the date
    assert [f.basis for f in facts] == ["", "consolidated"]          # basis only where stated
    named = et_page(f"Eternal Q4FY25 results. {PROFIT} {STORES}")    # the source names FY25
    assert extract_facts(Extractor("Q4 FY25"), named, "q")[0][0].period == "Q4 FY25"
    assert checked_basis("Standalone", "net profit Rs 174 crore") == ""  # source doesn't say
    assert checked_basis("Standalone", "Standalone results: ...") == "standalone"
    assert checked_period("March quarter", "the March quarter", "2026-04-28") == "unknown"
    assert checked_period("Q4 FY25", "results", "20250501") == "Q4 FY25"   # PDF date format
    assert checked_period("Q4 FY25", "results", None) == "unknown"


def _draft(text, ref):
    return Draft(answer="Keep expanding Blinkit's dark stores.", risks=["Competition"],
                 arguments=[Argument(title="The network is still growing fast", text=text,
                                     refs=[ref])], next_steps=["Track store economics"],
                 open_questions=[], confidence="medium",
                 slides=[Slide(action_title="Blinkit keeps adding stores each quarter",
                               points=["See argument 1."], refs=[ref])])


def test_validator_catches_a_figure_from_another_period(tmp_path):
    ws = Workspace.create("e1", root=tmp_path, mode="real", problem_statement=QUESTION)

    def fact(period):
        return f"F{ws.facts.add(Fact(engagement_id='e1', claim='Blinkit store count 2,243', value=2243, unit='stores', period=period, quote=STORES, source_url=ET, source_type='press', credibility=4))}"  # noqa: E501
    unknown, q4fy26 = fact("unknown"), fact("Q4 FY26")

    def flagged(text, ref):
        return [i for i in validate_draft(ws, _draft(text, ref)) if i["kind"] == "period_mismatch"]
    assert flagged("In FY2024-25 Blinkit ran 2,243 dark stores.", unknown)   # the old mislabel
    assert flagged("In FY2024-25 Blinkit ran 2,243 dark stores.", q4fy26)
    silent = flagged("Blinkit ran 2,243 dark stores.", q4fy26)               # mixed silently
    assert silent and "states no period" in silent[0]["detail"]
    assert not flagged("Latest available (Q4 FY26): Blinkit ran 2,243 dark stores.", q4fy26)


def test_fact_basis_column_and_old_databases(tmp_path):
    db = tmp_path / "facts.sqlite"
    old = sqlite3.connect(db)                       # an engagement made before the column
    old.execute("CREATE TABLE facts (id INTEGER PRIMARY KEY, engagement_id TEXT NOT NULL, "
                "claim TEXT NOT NULL, metric TEXT NOT NULL DEFAULT '', value REAL, unit TEXT "
                "NOT NULL DEFAULT '', entity TEXT NOT NULL DEFAULT '', period TEXT NOT NULL "
                "DEFAULT '', source_url TEXT NOT NULL, source_title TEXT NOT NULL DEFAULT '', "
                "source_date TEXT, quote TEXT NOT NULL, header TEXT NOT NULL DEFAULT '', "
                "source_type TEXT NOT NULL, credibility INTEGER NOT NULL, retrieved_at TEXT "
                "NOT NULL, hypothesis_ids TEXT NOT NULL DEFAULT '[]', verified INTEGER, "
                "verify_note TEXT)")
    old.commit()
    old.close()
    store = FactStore(db)
    fid = store.add(Fact(engagement_id="e", claim="c", source_url=ET, quote=PROFIT, value=174,
                         basis="consolidated", source_type="press", credibility=4))
    assert store.get(fid).basis == "consolidated"


def test_company_reporting_ranks_above_news():
    assert classify("https://www.eternal.com/press-release/q4fy26-results.pdf") == "filing"
    assert classify("https://www.asianpaints.com/investor-presentation-fy25.pdf") == "filing"
    assert classify("https://www.livemint.com/companies/press-release/x.html") == "press"
    assert classify("https://www.stockezee.com/stocks/asianpaint/results") == "trade"
    assert classify("https://www.financeoutlookindia.com/news/fastcommerce-platform-eternal-"
                    "unveils-q4fy25-financial-results-nwid-5049.html") == "trade"   # news slug


def test_a_date_from_the_fetch_day_is_not_a_publication_date():
    # real-smoke-eternal-v2: a Q4 FY25 report came back dated the day of the run
    from consultant.research.web import published
    assert published(et_page(), "20261017").date == "2026-04-28"
    assert published(Page(ET, "t", "x", date="2026-10-17"), "20261017").date is None
    assert published(Page(ET, "t", "x", date="20261018"), "20261017").date is None


def _formula_run(tmp_path, eid, formulas):
    llm = AgentLLM([{"action": "research", "content": "How many bakeries are there in Pune?"},
                    {"action": "analyse", "content": "# bakeries per lakh people\n"
                                                     "RESULT = {'per_lakh': FACTS[1] / 70}",
                     "formulas": formulas},
                    {"action": "finish", "content": "Enter Pune."}])
    ws = Workspace.create(eid, root=tmp_path, mode="real", profile="agent-real",
                          problem_statement="Should a bakery chain enter Pune?")
    Agent(llm, ws, web=object()).run()
    return ws, json.loads((ws.dir / "deliverables" / "validation.json").read_text())


def test_derived_figures_are_live_formulas(tmp_path, fake_research):  # noqa: F811
    ws, report = _formula_run(tmp_path, "f1", [{"name": "per_lakh", "expression": "F1 / 70"}])
    model = load_workbook(ws.dir / "deliverables" / "model.xlsx")["Model"]
    assert model["C2"].value == "=Inputs!$C$2 / 70"                 # live, references F1
    assert report["xlsx"]["formulas"] == 1 and not report["formula_issues"]
    ws, report = _formula_run(tmp_path, "f2", [])                  # pasted value only
    assert any("no live formula" in i for i in report["formula_issues"])
    assert report["passed"] is False
