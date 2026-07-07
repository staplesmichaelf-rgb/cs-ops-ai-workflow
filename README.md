# Customer Success Operations Workflow

An end-to-end AI workflow for a B2B SaaS customer success org (~750 accounts): daily account
review, prioritization, 24/7 inbound issue routing, structured check-in support, output quality
review, targeted intervention planning, and a premium weekly full-history account deep-dive —
plus a dashboard for reviewing it all, and a fully measured token/cost model against a
$50,000/year budget.

## Quick start

```bash
cd cs-workflow
pip3 install --user anthropic tiktoken openpyxl   # anthropic only needed if you set an API key

python3 run_workflow.py                    # 1. runs the full workflow, 5 end-to-end scenarios
python3 dashboard/build_dashboard_data.py  # 2. aggregates outputs/logs for the dashboard
python3 -m http.server 8743 --directory dashboard   # 3. serve the dashboard
# open http://localhost:8743
```

`token_math/build_workbook.py` (optional, only needed if you want to regenerate the .xlsx):
```bash
python3 token_math/build_workbook.py
```

No API key is required to run any of this (see "How LLM calls work" below). If you export
`ANTHROPIC_API_KEY`, `src/llm_client.py` automatically switches to live API calls with no other
code changes.

## What gets produced

- `logs/token_usage_log.csv` — every LLM call made, with measured input/output tokens, model,
  cost, retry count, and eval result. This is the ground truth for the token math.
- `outputs/<run_id>/*.json` — every structured output from every stage, for every one of the 5
  representative runs (`run_01`...`run_05`, plus `run_premium` for the deep-dive capability).
- `dashboard/index.html` + `dashboard/dashboard_data.json` — a CS-leader-facing dashboard (no
  code/JSON in view) covering portfolio health, priority queue, issues, check-ins, quality
  review, interventions, and token/cost economics.
- `token_math/Token_Math_Workbook.xlsx` — the completed Token Math Template, Scenario Analysis,
  and Candidate Assumptions tabs, with live formulas (not hardcoded numbers) tracing back to the
  measured log.

## Architecture

Each workflow stage is its own module in `src/`, and every one follows the same pattern: build a
real prompt from the CSV data -> call the LLM (`src/llm_client.py`) -> validate the structured
output against a schema, retrying once if invalid (`src/eval_checks.py`) -> apply a deterministic
routing/escalation guardrail where relevant -> log tokens/cost (`src/logging_utils.py`) -> save
the output as JSON.

| Stage | Module | Model | Operating area |
|---|---|---|---|
| 1a. Account risk triage (batched) | `stage1_account_review.py` | Haiku | Account monitoring |
| 1b. Portfolio pattern detection | `stage1_account_review.py` | Sonnet | Account monitoring |
| 2. Prioritization narratives | `stage2_prioritization.py` | Haiku | Prioritization |
| 3a/3b. Ticket triage + escalation packet | `stage3_inbound_issues.py` | Haiku/Sonnet | Inbound issue handling |
| 4a/4b. Check-in prep + follow-up/continuity | `stage4_checkins.py` | Sonnet | Check-in support |
| 5a/5b. Quality first-pass + correction | `stage5_quality_review.py` | Haiku/Sonnet | Output quality review |
| 6a/6b. Intervention design + measurement | `stage6_interventions.py` | Opus | Intervention planning |
| 7a/7b. Memory indexing + eval audit | `stage7_memory_and_eval.py` | Embedding/Sonnet | Memory/retrieval, Eval/QA |
| 8a/8b. Off-hours health alert + escalation | `stage8_offhours_escalation.py` | Haiku/Sonnet | 24/7 responsiveness |
| 9. Weekly full-history deep-dive (Premium) | `stage9_deep_dive.py` | Opus | Account monitoring (premium) |

**Routing/escalation guardrails** (`eval_checks.apply_routing_guardrail`) are deterministic code,
not another LLM call: they can only *upgrade* a route (e.g. Haiku's "immediate_resolution") to
something safer (e.g. "escalation") based on hard rules — high severity + negative sentiment,
high contract value, or risk keywords — never soften it. This is the reliability backstop.

`run_workflow.py` runs 5 representative business-day cycles (`run_01`-`run_05`) touching every
stage across different accounts/tickets/check-ins, plus a `run_premium` demonstration of the
deep-dive capability for one account per portfolio segment (Enterprise/Mid-Market/SMB).

## How LLM calls work (no API key needed)

This build environment has no `ANTHROPIC_API_KEY`. Per the assessment's allowance for measuring
tokens with "an official tokenizer (OpenAI or Anthropic) run on your real prompts and the
provided data," `src/llm_client.py` works in two modes:

- **Offline (default)**: each stage module supplies a deterministic response synthesizer that
  authors a realistic, data-grounded completion (not generic placeholder text — it reasons from
  the account's actual health score, tickets, notes, etc.). The exact prompt and completion text
  is tokenized with `tiktoken` (`cl100k_base` — src/tokenizer.py), a documented proxy for
  Claude's tokenizer, and priced from `src/pricing.py`.
- **Live**: if `ANTHROPIC_API_KEY` is set, `llm_client.complete()` calls the real Messages API
  instead and reads `usage.input_tokens`/`usage.output_tokens` straight off the response. No
  other code changes — every prompt, schema check, and guardrail is identical either way.

## Token economics (see Token_Math_Workbook.xlsx for full detail)

| Tier | Annual cost | % of $50,000 budget |
|---|---|---|
| Lean (stages 1-8, TRUE 24/7 continuous monitoring + daily/weekly/biweekly ops) | $1,935 | 3.9% |
| Premium (weekly full-history deep-dive, all 750 accounts) | $2,911 | 5.8% |
| **Recommended (Lean + Premium)** | **$4,846** | **9.7%** |

The Lean tier was revised up from an initial $242/year after an operating-scope review found the
account-monitoring cadence only ran once/business day -- under-covering nights/weekends relative
to the scope's "24/7 monitoring... for account-health changes" requirement. It now runs the same
batched scan 8x/day, every calendar day (see `src/pricing.py`'s cadence factors and the
Token Math Template's `account_review_batch` / `portfolio_pattern_scan` rows).

Breakeven: at this richness, $50,000/year is fully consumed around **~7,738 accounts (~10.3x
today's portfolio)**. The workbook's Scenario Analysis tab also covers Scaled (5x portfolio),
Maximum-defensible-richness (daily cadence), a labeled NOT-RECOMMENDED case (what it would take
to force ~88% utilization at 750 accounts), an incident Stress case, and an Optimized (caching)
case — with the tradeoffs for each spelled out in Candidate Assumptions.

## Data

`data/` contains the provided synthetic CSVs unchanged. `src/stage9_deep_dive.py` additionally
synthesizes an illustrative ~2-year account history (weekly usage, tickets, call notes) per
account for token-sizing the Premium capability, since the provided dataset only spans 3 weeks —
clearly documented in that module's docstring and in Candidate Assumptions, per the assignment's
allowance to "create additional mock examples if needed."
