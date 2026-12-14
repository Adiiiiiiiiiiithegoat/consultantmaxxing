# consultantmaxxing

An AI strategy/management consultant. Give it a business problem; one tool-using agent
researches the open web (every fact stored with its URL and a verbatim quote), runs every
number in a sandbox, writes up its answer citing that evidence, and delivers:

- `memo.md`: answer first, supporting arguments with evidence ids, risks, next steps
- `storyline.json` / `storyline.md`: slides with action titles that read as a story
- `model.xlsx`: inputs (every fact with its source, every assumption labelled) and a model
  sheet with live formulas
- `sources.md`: sources appendix with credibility labels and verification status
- `assumptions.md`: estimates, confidence, what would change the answer
- `validation.json`: every number traced to a fact, analysis or assumption

Design and phases: [PLAN.md](PLAN.md). Build log and results: [PROGRESS.md](PROGRESS.md).

**Results** (case mode, judged by Opus on a 9-dimension rubric, 1-5): on the 15 held-out
test cases the agent scored 3.42 vs 3.21 for plain Sonnet and 3.44 for plain Opus; with
playbooks mined only from other cases it beat plain Opus on 25 untouched cases (3.60 vs
3.38). Communication is its weakest dimension. Details in PROGRESS.md.

## Setup

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), git, and either
[Claude Code](https://claude.com/claude-code) logged in to a Claude plan (recommended) or
a Groq key (free tier, much weaker and slower).

```bash
git clone <this repo> consultantmaxxing
cd consultantmaxxing
uv sync
cp .env.example .env              # only needed for Groq/Ollama/API keys
git config core.hooksPath .githooks
uv run pytest                     # offline suite, no API calls
```

### Choosing models
Code never names a model; it asks for a **role** (agent, research_associate,
web_researcher, partner, extractor, judge, interviewer, baseline). `CONSULTANT_MODELS_FILE`
picks the role-to-model map in `config/`:

| File | What runs |
|---|---|
| `models.claude.yaml` | **Recommended.** Claude via the Claude Code CLI on your plan, no API key: agent on Opus, research on Sonnet, web research with Claude's own WebSearch/WebFetch |
| `models.claude-sonnet.yaml` | Same, agent on Sonnet (cheaper) |
| `models.yaml` (default) | Groq free tier (`GROQ_API_KEY`), local Ollama for extraction |
| `models.small.yaml` | Every role on a small Groq model or Ollama |

```powershell
$env:CONSULTANT_MODELS_FILE = "models.claude.yaml"      # PowerShell
export CONSULTANT_MODELS_FILE=models.claude.yaml        # bash
```

Other providers (Anthropic or OpenAI API, anything OpenAI-compatible) are config only: add a
provider and point roles at it. Keep the judge on a different model from the writer where
you can.

### Keys (`.env`, only for API providers)
| Variable | Needed for |
|---|---|
| `GROQ_API_KEY` | `models.yaml` / `models.small.yaml`. Comma-separate keys from different Groq orgs to add capacity |
| `OLLAMA_BASE_URL` | local models (default `http://localhost:11434`) |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` | if you point roles at those APIs |
| `CONSULTANT_BLOCK_MODELS` | optional: comma-separated models the client must refuse |

## Run an engagement

```bash
uv run consult new "Why did Asian Paints' EBITDA margin change in FY24, and what should it do?"
uv run consult new "..." --profile agent-partner   # adds one partner review and revision
uv run consult list                                 # engagements and their progress
uv run consult resume <engagement-id>               # continue after a stop
uv run consult ui                                   # dashboard: agent steps, facts, deliverables
uv run consult compare problem.md human_answer.md   # blinded A/B against a human answer
```

Each turn the agent researches a question, runs an analysis in the sandbox, or finishes.
Its answer is written up citing facts (F#), analyses (A#) and labelled estimates (S#); a
validator checks every number, and any it can't trace is removed and listed. Output goes
to `engagements/<id>/deliverables/`. Every step is saved, so a crash, Ctrl-C or usage
limit loses nothing: `consult resume` picks up where it stopped.

### Profiles (`config/budgets.yaml`)
| Profile | Used by | Caps |
|---|---|---|
| `agent-real` | `consult new` (default) | 40 searches, 80 pages, 6 analyses, 10 research questions, 400K tokens of Claude web calls (then DuckDuckGo) |
| `agent` | `consult eval system` (case mode) | 8 client questions, 4 analyses, 3 research questions |
| `agent-partner` | opt-in | `agent` plus one partner review |
| `agent-clean`, `agent-v1`..`v4` | experiments | see comments in the file |

A run that hits a cap still delivers, with the unresolved points listed as open questions.

## Guardrails
- **Rate limits:** per-model limiter and disk cache for API providers; Claude usage limits
  are waited out, then the run stops cleanly and can be resumed.
- **Sourcing:** a fact cannot be stored without a URL and a verbatim quote; quotes and values
  are re-checked on our own fetch of the page; the company's own reports and exchange
  filings rank above press; fiscal periods come from the source, never the question.
- **No maths in prose:** numbers come from sandboxed code (no network, timeout, memory cap)
  with live formulas in the spreadsheet; the validator flags any number it can't trace.
- **Honesty:** calibrated confidence, explicit open questions, risks disclosed even without
  a mitigation.
- **Polite research:** robots.txt respected, per-host delays, identified user-agent; no
  bot-protection evasion.

## Private knowledge base (optional)

The case library and playbook mining used two copyrighted PDFs that are **not** in this repo.
If you have them, put them in `data/private/` and run `uv run consult knowledge build`
(LLM calls). Everything derived stays in gitignored `data/derived/` and `data/index/`.
Without them the system still runs in real mode (`consult new`); case-mode evals need the
cases. The playbooks in `skills/` and `skills_clean/` are committed and original.

## Evaluation
`consult eval system|baseline|facts|partner|backtests|retrieval` and `consult report`.
Commands, order and pass criteria: [DEFERRED_EVALS.md](DEFERRED_EVALS.md). Iterate on
train cases only; the 15 held-out test cases have been used once and are not tuned on.

## Development
```bash
uv run pytest            # offline suite (mocked/recorded LLM responses)
uv run pytest -m live    # live smoke tests: real calls, keep rare
uv run ruff check .
```
Layout: `consultant/agent.py` (the agent loop), `consultant/agents` (research associate,
storyliner, partner, interview helpers), `consultant/llm` (providers incl. `claude_cli`,
limiter, cache, structured output), `consultant/research` (search, fetch, extraction, fact
store, verification), `consultant/analysis` (sandbox, templates), `consultant/workspace`,
`consultant/deliverables`, `consultant/knowledge`, `consultant/evals`, `consultant/ui`,
`consultant/cli.py`, `skills/`, `config/`.

## Note on source material
Case and framework material used to build and evaluate the agent is copyrighted and is not
distributed with this repository.
