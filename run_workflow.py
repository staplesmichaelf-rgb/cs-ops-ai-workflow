#!/usr/bin/env python3
"""
Single entry point for the CS operations workflow simulation.

Usage:
    python3 run_workflow.py

Runs 5 representative end-to-end cycles across the full operating scope
(account review -> prioritization -> inbound issue handling -> check-in
support -> quality review -> targeted intervention planning -> routing /
escalation, plus memory/retrieval indexing and a weekly eval audit), against
the provided synthetic datasets. Every LLM call is logged to
logs/token_usage_log.csv with measured input/output tokens and cost; every
structured output is saved under outputs/<run_id>/.

See README.md for the full write-up of the architecture and cost model.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import logging_utils as log
from src.data_loader import Dataset
from src.stage1_account_review import run_account_review_batch, run_portfolio_pattern_scan
from src.stage2_prioritization import run_prioritization
from src.stage3_inbound_issues import run_inbound_issues
from src.stage4_checkins import run_checkin_cycle
from src.stage5_quality_review import run_quality_review
from src.stage6_interventions import design_intervention, measure_intervention
from src.stage7_memory_and_eval import run_memory_indexing, run_weekly_eval_audit
from src.stage8_offhours_escalation import run_offhours_monitor
from src.stage9_deep_dive import run_deep_dive


def chunk(lst, i, j):
    return lst[i:j]


def run_cycle(ds, run_id, label, *, ticket_slice, checkin_index=None,
              quality_slice=None, run_memory_and_audit=False,
              run_intervention_design=False, run_intervention_measure_plan=None,
              run_offhours=False):
    print(f"\n=== {run_id}: {label} ===")
    t0 = time.time()
    all_account_ids = ds.account_ids()

    triage = run_account_review_batch(ds, run_id, all_account_ids)
    pattern_scan = run_portfolio_pattern_scan(ds, run_id, triage)
    priority = run_prioritization(ds, run_id, triage, top_k=5)

    tickets = chunk(ds.support_tickets, *ticket_slice)
    ticket_results = run_inbound_issues(ds, run_id, tickets)

    checkin_result = None
    if checkin_index is not None:
        checkin = ds.scheduled_checkins[checkin_index]
        checkin_result = run_checkin_cycle(ds, run_id, checkin)

    quality_results = None
    if quality_slice is not None:
        outputs = chunk(ds.junior_outputs, *quality_slice)
        quality_results = run_quality_review(ds, run_id, outputs)

    intervention_plan = None
    if run_intervention_design:
        top_pattern = (pattern_scan.get("patterns") or [None])[0]
        if top_pattern:
            intervention_plan = design_intervention(ds, run_id, top_pattern)

    intervention_measurement = None
    if run_intervention_measure_plan is not None:
        intervention_measurement = measure_intervention(ds, run_id, run_intervention_measure_plan)

    memory_index = None
    eval_audit = None
    if run_memory_and_audit:
        memory_index = run_memory_indexing(ds, run_id)
        eval_audit = run_weekly_eval_audit(ds, run_id, ticket_results, quality_results)

    offhours_results = None
    if run_offhours:
        offhours_results = run_offhours_monitor(ds, run_id)

    elapsed = time.time() - t0
    summary = {
        "run_id": run_id, "label": label, "elapsed_seconds": round(elapsed, 2),
        "accounts_reviewed": len(all_account_ids),
        "critical_accounts": len([a for a in triage.get("accounts", []) if a["risk_tier"] == "critical"]),
        "portfolio_patterns_found": len(pattern_scan.get("patterns", [])),
        "top_priority_accounts": [n["account_id"] for n in priority["narratives"]],
        "tickets_processed": len(tickets),
        "tickets_escalated": len([r for r in ticket_results if r["final_route"] == "escalation"]),
        "guardrail_overrides_tickets": len([r for r in ticket_results if r["guardrail_overridden"]]),
        "checkin_processed": checkin_result["checkin_id"] if checkin_result else None,
        "quality_outputs_reviewed": len(quality_results) if quality_results else 0,
        "quality_flagged_for_correction": len([r for r in (quality_results or []) if r["review"]["route"] != "auto_approve"]),
        "intervention_designed": intervention_plan.get("intervention_id") if intervention_plan else None,
        "intervention_measured": intervention_measurement.get("intervention_id") if intervention_measurement else None,
        "intervention_verdict": intervention_measurement.get("verdict") if intervention_measurement else None,
        "offhours_events_processed": len(offhours_results) if offhours_results else 0,
    }
    log.save_output(run_id, "run_summary", run_id, summary)
    print(json.dumps(summary, indent=2))
    return summary, intervention_plan


def main():
    log.reset_log()
    ds = Dataset()

    summaries = []

    s1, _ = run_cycle(
        ds, "run_01", "Monday business-day cycle (2026-04-27): account review, priority queue, 3 inbound tickets, urgent check-in prep",
        ticket_slice=(0, 3), checkin_index=0, run_offhours=True,
    )
    summaries.append(s1)

    s2, _ = run_cycle(
        ds, "run_02", "Tuesday business-day cycle (2026-04-28): account review, priority queue, 3 inbound tickets, renewal check-in",
        ticket_slice=(3, 6), checkin_index=1,
    )
    summaries.append(s2)

    s3, _ = run_cycle(
        ds, "run_03", "Wednesday business-day cycle (2026-04-29): account review, priority queue, 3 inbound tickets, mobile-adoption check-in, first batch of quality review",
        ticket_slice=(6, 9), checkin_index=2, quality_slice=(0, 4),
    )
    summaries.append(s3)

    s4, iv_plan = run_cycle(
        ds, "run_04", "Thursday business-day cycle (2026-04-30): account review, priority queue, remaining inbound tickets, expansion check-in, second batch of quality review, weekly memory index + eval audit, biweekly intervention design",
        ticket_slice=(9, 12), checkin_index=3, quality_slice=(4, 8),
        run_memory_and_audit=True, run_intervention_design=True,
    )
    summaries.append(s4)

    s5, _ = run_cycle(
        ds, "run_05", "Friday business-day cycle (2026-05-01): account review, priority queue, automation check-in, off-hours health alert, biweekly intervention measurement (from run_04's design)",
        ticket_slice=(11, 12), checkin_index=4, run_offhours=True,
        run_intervention_measure_plan=iv_plan,
    )
    summaries.append(s5)

    print("\n=== run_premium: Weekly full-context strategic deep-dive (premium capability) ===")
    deep_dive_accounts = ["A008", "A001", "A013"]  # Enterprise, Mid-Market, SMB sample
    for aid in deep_dive_accounts:
        run_deep_dive(ds, "run_premium", aid)
    print(f"Ran weekly full-context deep-dive for {len(deep_dive_accounts)} sample accounts: {deep_dive_accounts}")

    overall_path = log.save_output("_aggregate", "all_run_summaries", "summary", summaries)
    print(f"\nSaved aggregate run summaries to {overall_path}")
    print(f"Full token/cost log at {log.TOKEN_LOG_PATH}")


if __name__ == "__main__":
    main()
