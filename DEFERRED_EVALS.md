# Deferred live evaluations

Build-only mode (see CLAUDE.md) deferred every gate check that needs live LLM calls. Run
them in this order once a paid key is available. All runners resume from where they stopped.

## 0. Before running anything
1. Put the paid key in `.env` (e.g. `ANTHROPIC_API_KEY=...`).
2. In `config/models.yaml`, point the roles at the paid models (e.g.
   `model: anthropic/claude-sonnet-5-5`) and add their limits under `models:`.
   Keep the judge on a different model family from the writer where possible.
3. Remove the `CONSULTANT_BLOCK_MODELS=...` line from `.env` (it reserves gpt-oss-120b).
4. `uv sync && uv run pytest` must be green (offline suite).
5. `uv run pytest -m live tests/test_live.py`: one call per configured provider.

## 1. Phase 1: evaluation foundation
| # | Check | Command | Pass criterion |
|---|---|---|---|
| 1.1 | Simulator reveals only relevant data | `uv run pytest -m live tests/test_simulator.py` | 8/8 relevant, 0/5 irrelevant (passed once on Groq, 2026-10-13) |
| 1.2 | Judge discrimination | `uv run pytest -m live tests/test_judge.py -s` | strong beats flawed by ≥1.0 on ≥4/5 (5/5 on Groq 2026-10-13; 5/5 again 2026-10-14 after the process/outcome split; re-run: efficiency is now measured, not judged) |
| 1.3 | Baseline on the 15 test cases | `uv run python -m consultant.evals.baseline` | all 15 in `eval_results/baseline/`, summary in `eval_results/baseline.json` |

Notes for 1.3: the pinned worktree `D:/Projects/consultantmaxxing/consultantmaxxing-baseline` (commit
`b557bfe`) holds a partial Groq run (0/15 finished; cached calls replay free). If roles
change to a paid model, rerun from scratch in the main checkout instead: the baseline must
use the same model as the system's engagement manager, and each result records
`code_version`. Rerun 1.1 and 1.2 too if the interviewer/judge model changes.

## 2. Phase 2: research layer
| # | Check | Command | Pass criterion |
|---|---|---|---|
| 2.1 | Fact-finding accuracy (30 gate questions: 20 dev + the 10 verified fresh questions held out) | `uv run python -m consultant.evals.fact_finding` | `accuracy_heldout` ≥ 70% within tolerance (held-out per-question detail is not printed; iterate on dev) |
| 2.2 | Citation verifier | same run (`eval_results/fact_finding/summary.json`) | `verifier_rate` ≥ 0.90 |
| 2.3 | No deliverable-eligible fact without a source | same run | `eligible_without_source` = 0 (also schema-enforced and unit-tested) |
| 2.4 | Dev set for iteration (not a gate) | `uv run python -m consultant.evals.fact_finding --dev` | used to debug before 2.1 |

Notes: an interrupted attempt on Groq (gpt-oss-20b + local qwen3:4b-instruct extractor)
got 2/5 before it was stopped; the table/prose fixes made after it are untested live.
Iterate on the dev set, not the 20 gate questions.

## 3. Phase 4: playbooks + retrieval
Ran offline and passed (leakage, retrieval 95.5% top-5, originality); nothing deferred.
Re-run after changing the index: `uv run pytest tests/test_knowledge.py`.

## 4. Phase 5: agents + engagement loop
| # | Check | Command | Pass criterion |
|---|---|---|---|
| 5.1 | 3 train cases end-to-end in case mode | `uv run python -m consultant.evals.run_system cases --split train --n 3 --name system-train` | all 3 complete within budget (`within_budget` = 3), all artefacts in each workspace |
| 5.2 | Partner catches seeded flaws | `uv run python -m consultant.evals.partner_eval` | all 5 caught as blocking (named kind, major/critical) and the clean draft approved (comments allowed); `pass` in the output checks both |
| 5.3 | One real-mode run on a simple public-company question | `uv run python -m consultant.evals.run_system real "Why did Asian Paints' margins change in FY24?"` | completes; deliverables written; facts verified |
| 5.4 | Token actuals | printed per model at the end of every `consult new` / eval run (tracer usage) | replace the PROGRESS.md estimate |

Use a 5-case **train** subset (`--n 5`) for iteration; never iterate on the test split.

**Re-run plan after the answer-quality changes (2026-10-14).** Use 6 train cases: the
original 3 (p012, p017, p025) plus the next 3 in the train order (p031, p033, p039), which no
fix was developed against. Same model for system and baseline.

**On Claude via the Pro subscription** (`config/models.claude.yaml`: Sonnet for EM, research,
analyst, storyliner, partner and baseline; Opus for the judge; Haiku for the interviewer and
extraction; `claude` budget profile). No API key is used (llm/claude_cli.py strips it). One
line in a plain PowerShell terminal (resumable: rerun the same line after any stop):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval system --split train --n 6 --name system-train6 --profile claude; uv run consult eval baseline --split train --n 6 --name baseline-train6; uv run consult eval partner
```
Then the comparison:
```
uv run python -c "from consultant.evals.report import *; from consultant.config import ROOT; print(gate(load_rows(ROOT/'eval_results','system-train6'), load_rows(ROOT/'eval_results','baseline-train6')))"
```
Expected time on Pro (from one measured case-mode engagement, 2026-10-14: 5 min 45 s, 35
calls, ~140K tokens, ~4% of the 5-hour window): system ~35 min for 6 cases (~24% of a window);
baseline ~15 min (~6-12%); judge 24 Opus calls ~15 min (not measured; ~12-24%); partner eval
~1 min. About 1-1.5 hours and roughly half of one 5-hour window if it starts in a fresh
window and nothing else (including Claude Code sessions) uses the plan meanwhile. If the
limit is hit, calls wait and retry every 20 minutes until the window resets (worst case adds
up to ~5 hours); nothing is lost.

Report the original 3 and the new 3 separately as well as together. Fact-finding: report
`accuracy_heldout`; the 10 spot-checked fresh questions are the held-out set (wired in 2026-12-12).

**Done 2026-10-14** (system 2.67 vs baseline 3.04; fixed-judge reference 2.63 vs 3.31, see
PROGRESS.md). Superseded by the re-run below.

**Re-run after the context-loss fixes (branch `fix-context-loss`).** System on the 6 studied
train cases plus the next 6 in train order (p042, p044, p046, p049, p054, p056: nothing was
developed against them). Baseline only on the new 6; the studied 6 reuse the baseline runs
re-judged with the fixed judge (`baseline-train6-j2`, copied in). Same models config, fixed
judge for everything. One line in a plain PowerShell terminal, resumable (rerun the same
line after any stop):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; New-Item -ItemType Directory -Force eval_results\baseline-train12 | Out-Null; Copy-Item eval_results\baseline-train6-j2\*.json eval_results\baseline-train12\; uv run consult eval system --split train --n 12 --name system-train12-v2 --profile claude; uv run consult eval baseline --split train --n 12 --name baseline-train12; uv run python -m consultant.evals.report --system system-train12-v2 --baseline baseline-train12 --split
```
The last command prints three tables: studied 6, untouched 6, combined. If the studied 6
improve much more than the untouched 6, the fixes fitted the cases we read. Note: cases 7-12
were in the simulator calibration set (the interviewer's matching, not the system); the new
interview rules were checked on train cases 13+ only. Expected: system ~1.5-2 h (12 cases,
fewer questions but a reconcile step and prompt replies), baseline ~15 min, judge 36 Opus
calls; roughly one 5-hour window, so a limit wait is possible (calls wait and resume).

**Done 2026-10-16:** system 3.06 vs baseline 3.34 (untouched 6: 2.98 vs 3.37). The system
wins structure, hypotheses and maths; loses key insight, recommendation, communication and
efficiency.

**Ablations (branch `ablations`).** Three variants on the same 12 train cases, each under
its own name; the default system is unchanged.
- A `ablation-a-opus`: `CONSULTANT_MODELS_FILE=models.claude-opus.yaml` (Opus for the
  engagement manager and storyliner, incl. its repair pass), `claude` profile.
- B `ablation-b-single`: `claude-single` profile (`synthesis: single`): pipeline as now up
  to the decision model; one storyliner call writes from the problem statement, full
  transcript, decision model and all facts; partner review; one revision if it blocks (also
  reviewed); best-reviewed draft ships; repair pass as before.
- C `ablation-c-baseplus`: `consult eval baseline --plus`: baseline + all playbooks in its
  system prompt + an `analyse` action that runs the sandbox (max 4 runs on top of 8 questions).
One line in a plain PowerShell terminal, resumable (rerun the same line after any stop):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval system --split train --n 12 --name ablation-b-single --profile claude-single; uv run consult eval baseline --split train --n 12 --name ablation-c-baseplus --plus; $env:CONSULTANT_MODELS_FILE="models.claude-opus.yaml"; uv run consult eval system --split train --n 12 --name ablation-a-opus --profile claude; uv run python -m consultant.evals.report --compare system-train12-v2 baseline-train12 ablation-a-opus ablation-b-single ablation-c-baseplus
```
Prints one table per group (studied 6, untouched 6, all 12), one column per run, on the
cases every run has finished. Order is cheapest first: B's investigation makes the same calls
as system-v2, so it should replay from `.llm_cache` (only synthesis and judging are new); A
is the expensive one (Opus for every manager call). Don't pick a winner from this: confirm it
on 6 new train cases first: the next 6 in train order are p059, p065, p068, p073, p075, p081
(their real interviews were among the 31 used, in aggregate only, to check the interview
rules; no variant was built against them).

**Done 2026-10-16:** C won: 3.51 overall (untouched 6: 3.46) vs baseline 3.34 (3.37); A
(Opus brain) 3.23, B (single-brain synthesis) 2.98.

**Confirmation of C on the next 6 train cases (p059, p065, p068, p073, p075, p081).** No code
change. Three runs: C with the current models, plain Sonnet baseline, and C with Opus as the
agent (`models.claude-opus-agent.yaml`: only the `baseline` role moves to Opus; simulator and
judge unchanged). `--n 18` takes the first 18 train cases; the runner skips any case whose
result file exists, so the first 12 are seeded by copying: C's and the baseline's real
12-case results (giving 18-case pools), and C's 12 as skip markers for the Opus run, deleted
after it so that run holds only the new 6. One line in a plain PowerShell terminal,
resumable (rerun the same line after any stop):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; foreach ($r in "c-train18","baseline-train18","c-opus-new6") { New-Item -ItemType Directory -Force eval_results\$r | Out-Null }; Copy-Item eval_results\ablation-c-baseplus\*.json eval_results\c-train18\; Copy-Item eval_results\baseline-train12\*.json eval_results\baseline-train18\; Copy-Item eval_results\ablation-c-baseplus\*.json eval_results\c-opus-new6\; uv run consult eval baseline --split train --n 18 --name c-train18 --plus; uv run consult eval baseline --split train --n 18 --name baseline-train18; $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"; uv run consult eval baseline --split train --n 18 --name c-opus-new6 --plus; Get-ChildItem eval_results\ablation-c-baseplus\*.json | ForEach-Object { Remove-Item "eval_results\c-opus-new6\$($_.Name)" }; uv run python -m consultant.evals.report --compare c-train18 baseline-train18 c-opus-new6; uv run python -m consultant.evals.report --system c-train18 --baseline baseline-train18 --split
```
Output: `--compare` runs on the cases all three have, i.e. the new 6 (its "Studied 6" table
is empty, "Untouched" and "All" are the new 6). `--split` pools C vs baseline: studied 6,
untouched 12, and **Combined = all 18**. The summary file `eval_results/c-opus-new6.json` is
written before the markers are deleted, so its averages include C's 12; use the tables, not
that file. Expected time (from C's 12-case run: ~24 min of agent and judge calls): C ~12 min,
baseline ~8 min, C-Opus ~15-25 min, about 45 min in all; a usage-limit wait resumes itself.
Pass: C beats the baseline on the new 6 and on the pooled 18. If C-Opus beats C by a clear
margin, the rebuild uses Opus for the agent.

**Done 2026-10-16:** new 6: C 3.28, baseline 3.15, C with Opus 3.52. Pooled 18: C 3.43 vs
baseline 3.28 (untouched 12: 3.37 vs 3.26). The rebuild uses Opus for the agent.

**Single agent (PLAN.md 5b, branch `single-agent`).** `consult eval system` now runs the agent
(`consultant/agent.py`); the commands above ran the old pipeline, deleted 2026-12-12
(check out a commit before that to reproduce them). Run the gates in this order, each line in a plain PowerShell terminal; each is
resumable (rerun the same line after any stop; finished cases are skipped).

*Gate 1: no regression from wrapping C into the product (18 train cases).* C with Opus has only
the new 6, so it first runs on the first 12 (seeded with its 6), then the agent on all 18:
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"; New-Item -ItemType Directory -Force eval_results\c-opus-train18 | Out-Null; Copy-Item eval_results\c-opus-new6\*.json eval_results\c-opus-train18\; uv run consult eval baseline --split train --n 18 --name c-opus-train18 --plus; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval system --split train --n 18 --name agent-train18; uv run python -m consultant.evals.report --compare c-opus-train18 agent-train18 c-train18 baseline-train18
```
Pass: `agent-train18` overall >= `c-opus-train18` overall in the "All (n = 18)" table, and
on the untouched 12. Expected: C-Opus 12 cases ~40-50 min; the agent ~3-5 min a case
(Opus turns, research via Sonnet + Haiku, write-up and repair), ~1.5 h for 18. Allow two
5-hour windows; a usage-limit wait resumes itself.

*Gate 1 rerun (after the 2026-10-17 fixes, PROGRESS.md).* Run 1 (`agent-train18`) failed:
3.41 vs 3.53. Rerun the agent only; C with Opus is already done. Interview turns up to the
first research action replay from the cache:
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval system --split train --n 18 --name agent-train18-v2; uv run python -m consultant.evals.report --compare c-opus-train18 agent-train18-v2 agent-train18
```
Pass: as gate 1 (`agent-train18-v2` >= `c-opus-train18` on all 18 and the untouched 12).
Also check: all 18 within budget, and no "stopped" rows.

*Gate 2: real mode, 2 smoke runs on public-company questions.* Same models file:
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult new "Why did Asian Paints' consolidated EBITDA margin change between FY2023-24 and FY2024-25, and what should management do about it?" --name real-smoke-asianpaints; uv run consult new "Should Eternal (Zomato) keep expanding Blinkit's dark-store network, given its FY2024-25 results?" --name real-smoke-eternal; foreach ($e in "real-smoke-asianpaints","real-smoke-eternal") { Get-ChildItem engagements\$e\deliverables | Select-Object Name; Get-Content engagements\$e\deliverables\validation.json }
```
If a run stops, continue it with `uv run consult resume <name>` (not `new` again). Pass: all
seven files in `deliverables/` (memo.md, storyline.md/.json, model.xlsx, sources.md,
assumptions.md, validation.json), `passed: true`, and every number in memo.md traceable to a
row in sources.md, model.xlsx or assumptions.md. Read the memo's "Figures removed as
unverified" list: a long list means the write-up isn't citing its evidence. ~10-20 min each.

*Gate 3: partner on vs off (the 6 new train cases, p059-p081).* The gate 2 fixes (2026-10-17)
changed the agent's prompts, so `agent-train18(-v2)` no longer matches the current code: both
arms run fresh, partner off first. Partner on then replays the off arm's investigation and
first draft from the cache; only its reviews, revision and repair are new:
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval system --split train --n 18 --skip 12 --name agent-new6-v3 --profile agent; uv run consult eval system --split train --n 18 --skip 12 --name agent-partner-new6 --profile agent-partner; uv run python -m consultant.evals.report --compare agent-new6-v3 agent-partner-new6 agent-train18-v2
```
The `--compare` tables cover the cases every run has (the new 6; `agent-train18-v2` is for
reference, to see what the gate 2 fixes did on their own). Keep the flag only if partner-on
beats partner-off overall without losing key insight or recommendation; otherwise delete it.
~40-60 min (the off arm is a full run).

*Gate 3 result (2026-10-18):* partner off 3.56, on 3.44; the partner loses key insight and
recommendation, so it stays off by default. The user chose to keep it behind its flag
(`--profile agent-partner`) rather than delete it.

*Real mode with the Claude research backend (after 2026-10-18).* `consult new` (profile
`agent-real`) now researches through Claude's own WebSearch/WebFetch, DuckDuckGo as the
fallback. Rerun both gate 2 questions, then compare sourcing with the earlier runs:
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult new "Why did Asian Paints' consolidated EBITDA margin change between FY2023-24 and FY2024-25, and what should management do about it?" --name real-smoke-asianpaints-v2; uv run consult new "Should Eternal (Zomato) keep expanding Blinkit's dark-store network, given its FY2024-25 results?" --name real-smoke-eternal-v3; uv run python -m consultant.evals.real_report real-smoke-asianpaints real-smoke-asianpaints-v2 real-smoke-eternal real-smoke-eternal-v2 real-smoke-eternal-v3
```
If a run stops, `uv run consult resume <name>`. Pass: as gate 2 (seven deliverables,
`passed: true`). Look for: more facts and citations from company/filing sources than press,
facts labelled consolidated / standalone (all earlier runs: 0), fewer "period unknown", and
the removed-as-unverified list (no "31," from a date; no year-ago figure flagged when the
period is in the previous sentence). Also check the trace for `research_fallback` events
(how often DuckDuckGo took over) and `web: true` llm events (tokens and seconds per web
call). ~15-25 min each; each web call takes about a minute.

## 5. Phase 6: deliverables
Gate ran offline (validator, live formulas, action titles). Deferred live check:
| # | Check | Command | Pass criterion |
|---|---|---|---|
| 6.1 | Deliverables from real engagements validate | after 5.1/5.3: inspect `engagements/<name>/*/deliverables/validation.json` | `passed: true` for every engagement; any flags reviewed by hand |

## Final: test split (once; nothing is tuned after it)
The agent (Opus, `agent` profile: partner off, case mode) and the plain Sonnet baseline on
all 15 held-out test cases, judged by Opus (`models.claude.yaml`), on `main`. Fresh run
names (`eval_results/baseline` is an empty test-split stub from 2026-10-13, 0 cases scored).
The report goes under the gitignored `eval_results/` because its per-case table names the
cases. Resumable: rerun the same line after any stop; finished cases are skipped.
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; git checkout main; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval system --split test --name agent-test --profile agent; uv run consult eval baseline --split test --name baseline-test; uv run python -m consultant.evals.report --system agent-test --baseline baseline-test --out eval_results\EVAL_REPORT-test.md; Get-Content eval_results\EVAL_REPORT-test.md
```
Pass (Phase 7 gate): the agent beats the baseline on the aggregate judge score and on at
least 6 of 9 dimensions. Expected time on Pro: about 1-1.5 h (train 18 took ~27 min of Opus
calls with half of them cached; the test cases are uncached).

## 6. Phase 7: full evaluation (run last, in this order)
| # | Step | Command | Notes |
|---|---|---|---|
| 7.1 | Verify backtest outcomes | edit `consultant/evals/backtests.yaml`: check each `outcome` against a primary source, set `verified: true` | the runner skips unverified ones |
| 7.2 | Iterate on a 5-case **train** subset | `uv run python -m consultant.evals.run_system cases --split train --n 5 --name system-dev` | debug the weakest layer here, never on the test split |
| 7.3 | Baseline on the 15 test cases | `uv run python -m consultant.evals.baseline` | same model as the engagement manager (see 1.3) |
| 7.4 | Full system on the 15 test cases (once) | `uv run python -m consultant.evals.run_system cases --split test --name system-test --profile dev` | `--profile full` for the final run if budget allows |
| 7.5 | Backtests | `uv run python -m consultant.evals.backtests` | 3 real-mode runs |
| 7.6 | Report + gate | `uv run python -m consultant.evals.report` | writes EVAL_REPORT.md; gate: beat baseline on aggregate and ≥6/9 dimensions |

If 7.6 fails: fix the weakest layer using 7.2 (train cases), re-run 7.4 at most 3 times, then
escalate. Cost and time: see the token estimate in PROGRESS.md (Phase 5).

## 7. Phase 8: interface + hardening
| # | Check | Command | Pass criterion |
|---|---|---|---|
| 8.1 | Fresh clone → `consult new` completes a dev-profile engagement following the README | clone, `uv sync`, `cp .env.example .env` (add key), then `uv run consult new "<question>" --auto --profile dev` | deliverables written, `validation.json` passed |
| 8.2 | UI renders a live run | `uv run consult ui` while 8.1 runs | tree/hypotheses/facts update live (AppTest version passes offline) |

Partial on 2026-10-13: run 1 reached the partner review (bugs found and fixed); run 2 hit
the daily quota. Finish it with
`cd D:/Projects/consultantmaxxing/consultantmaxxing-smoke && CONSULTANT_MODELS_FILE=models.small.yaml uv run consult resume smoke-asianpaints-2`.

## Insight variants on the development set (done 2026-10-31; results in PROGRESS.md)
The current agent, plain Opus and V1-V4 on the 15 development cases (train cases after p081,
not in the test split, `data/derived/cases/dev_split.json`), judged by Opus. Resumable:
rerun the same line after any stop; finished cases are skipped. Plain Opus runs before V1
and V3, so their first sample reuses its cached interview and answer. The 10 confirmation
cases are not touched.
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; git checkout insight; $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"; uv run python -m consultant.evals.variants
```
Prints one table: each dimension and overall for agent, plain Opus, V1, V2, V3, V4.
Expected time: roughly 6 test-split runs' worth of calls on 15 cases (agent-like runs about
an hour each; V3 adds two uncached plain answers per case).

## Clean playbooks: agent-clean vs plain Opus (branch `confirmation`)
Replaces the confirmation run, which was cancelled unrun because `skills/` was mined from these 25
cases. The agent with `skills_clean/` on all 25 development and confirmation cases, and plain Opus
on the 10 confirmation cases (`opus-dev` covers the other 15), same judge (Opus). Run once; nothing
is tuned after it. Resumable: rerun the same line after any stop; finished cases are skipped.
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; git checkout confirmation; $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"; uv run python -m consultant.evals.confirm
```
Prints per-dimension means and wins, losses and ties per case: agent-clean vs plain Opus on the
development 15, the confirmation 10, those 25 and all 40 (adding `agent-test` and
`baseline-opus-test`), then the original agent vs agent-clean on the development 15. It refuses to
start unless the agent, baseline and judge roles are on Opus and the earlier runs are complete, and
prints no table until every case is scored.
Expected time: about 100 minutes for agent-clean, scaled from about an hour per 15 cases; plain
Opus is shorter.

## Wrap-up runs (2026-12-15), in this order; each is resumable, rerun the same line after a stop
Run in a plain PowerShell terminal (not inside Claude Code: low memory has killed runs there).

1. Live smoke from a fresh clone (README check + the agent after the legacy deletion), and the
   dashboard while it runs (second terminal, same folder: `uv run consult ui`):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing-fresh; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult new "Why did Asian Paints' EBITDA margin change in FY25, and what should it do?" --name smoke-fresh
```
   Pass: deliverables in `engagements\smoke-fresh\deliverables\`, "Validation: passed" (or
   flags listed in validation.json), and the dashboard shows the agent's steps and facts.

2. Fact-finding gate (the 10 fresh held-out questions run fresh; the 20 dev resume):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run python -m consultant.evals.fact_finding
```
   Pass: `accuracy_heldout` >= 0.70 and `verifier_rate` >= 0.90 in the printed summary.

3. Backtests (3 real-mode runs as of a past date, DuckDuckGo with date filter):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run consult eval backtests
```
   Reported, not gated: calls correct out of 3 and key-point recall.

4. Communication variant on the dev 15 (only the write-up differs from agent-clean, so the
   investigation should replay from the disk cache; new calls are the write-up and the judge):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"; uv run consult eval system --split dev --n 15 --name concise-dev --profile agent-concise; uv run python -c "from consultant.evals.variants import table; print(table(['agent-clean-dev','concise-dev','opus-dev']))"
```
   Rule, set before the run: adopt `concise` as the default if communication rises and the
   overall mean does not fall versus agent-clean-dev (3.48); otherwise it stays behind the flag.

## Follow-up runs (2026-12-18), can run in parallel; each resumable
5. Fact-finding dev half on Claude (fresh folder; held-out half NOT run yet):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run python -m consultant.evals.fact_finding --name fact-claude --split dev
```
   Diagnostic, not the gate: shows whether the held-out failure pattern (no value after the
   25K per-question token cap; unit blow-ups) reproduces on dev. Fixes are made on dev only;
   then the held-out half runs once into the same folder (`--split heldout`).

6. Concise write-up on agent-clean's saved dev investigations (write-up, repair and judge only):
```
cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude-opus-agent.yaml"; uv run python -m consultant.evals.rewrite agent-clean-dev concise-rw-dev agent-concise; uv run python -c "from consultant.evals.variants import table; print(table(['agent-clean-dev','concise-rw-dev','opus-dev']))"
```
   Rule, set before the run (same as before): adopt `concise` as the default if communication
   rises and the overall mean does not fall below agent-clean-dev's 3.48.

## Fact-finding after the page-token fix (2026-12-19)
Results of 5 and 6 are in PROGRESS.md. Run 7 done 2026-12-19 (85%, 95% after the unit fix); run 8 only if dev looks healthy (no
"research budget cap" briefs left). Both go into the new folder, so the pre-fix files aren't resumed.
7. `cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run python -m consultant.evals.fact_finding --name fact-claude-v2 --split dev`
8. `cd D:\Projects\consultantmaxxing\consultantmaxxing; $env:CONSULTANT_MODELS_FILE="models.claude.yaml"; uv run python -m consultant.evals.fact_finding --name fact-claude-v2 --split heldout`
   This is the gate (held-out >= 70%). One run; no fixes from its contents.
