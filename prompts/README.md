# Prompt Templates

These are the actual system prompts used by each workflow stage, extracted verbatim from the
`SYSTEM_*` constants in `src/`. Each stage builds a user-message prompt at runtime from the real
CSV data (see the corresponding `_build_*` / prompt-construction functions in each module) and
pairs it with the system prompt below.

| File | Stage | Model |
|---|---|---|
| `stage1_account_review__system_1a.md` | Account risk triage (batched) | Haiku |
| `stage1_account_review__system_1b.md` | Portfolio pattern detection | Sonnet |
| `stage2_prioritization__system.md` | Priority queue narratives | Haiku |
| `stage3_inbound_issues__system_3a.md` | Ticket triage/routing | Haiku |
| `stage3_inbound_issues__system_3b.md` | Escalation packet drafting | Sonnet |
| `stage4_checkins__system_prep.md` | Check-in prep brief | Sonnet |
| `stage4_checkins__system_followup.md` | Check-in follow-up + continuity | Sonnet |
| `stage5_quality_review__system_5a.md` | Quality first-pass review | Haiku |
| `stage5_quality_review__system_5b.md` | Quality correction/rewrite | Sonnet |
| `stage6_interventions__system_design.md` | Intervention design | Opus |
| `stage6_interventions__system_measure.md` | Intervention measurement | Opus |
| `stage7_memory_and_eval__system_audit.md` | Weekly eval audit | Sonnet |
| `stage9_deep_dive__system.md` | Weekly full-history deep-dive (Premium) | Opus |
