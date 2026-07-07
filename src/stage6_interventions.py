"""
Stage 6: Targeted intervention planning (biweekly cadence).

Two components, both Opus 4.7 -- this is the lowest-volume, highest-stakes
stage (a wrong segment-level call affects dozens of accounts at once), so it
gets the frontier model even though it costs the most per call:

  6a. intervention_design      - triggered by a Stage 1b portfolio pattern
      (e.g. a reporting/export complaint cluster). Produces a segment-level
      corrective action plan with an explicit success metric and a
      measurement date.
  6b. intervention_measurement - run at the NEXT biweekly cycle. Compares
      baseline vs. post-intervention metrics for the affected accounts and
      renders a verdict (worked / partial / did not work) plus a
      recommendation (scale up / adjust / abandon).

The dataset has no built-in "two weeks later" snapshot, so this stage
generates a small illustrative post-intervention metrics sample for the
affected accounts (clearly marked as synthetic, permitted by the assignment's
"you may create additional mock examples if needed"). The design/measurement
prompts, schemas, and eval logic are the real, reusable part.
"""

import json

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL = "claude-opus-4.7"

SYSTEM_DESIGN = """You are a customer success strategy lead. You are given a portfolio-level risk
pattern affecting multiple accounts (from a daily account-risk scan) and the underlying account
records. Design ONE targeted intervention.
Respond with ONLY JSON:
{"intervention_id":..., "target_pattern":..., "accounts_affected": [...],
 "root_cause_hypothesis":..., "action_plan": [...], "success_metric":...,
 "measurement_date":..., "owner":...}"""

SYSTEM_MEASURE = """You are a customer success strategy lead reviewing whether a prior intervention
worked. You are given the intervention plan, its success metric, and before/after data for the
affected accounts.
Respond with ONLY JSON:
{"intervention_id":..., "verdict": "worked"|"partial"|"did_not_work",
 "evidence":..., "recommendation":..., "next_action":...}"""


def design_intervention(ds, run_id, pattern):
    accounts_affected = pattern.get("accounts_affected", [])
    account_ctx = {aid: ds.accounts[aid] for aid in accounts_affected if aid in ds.accounts}
    prompt = "Design the intervention for this pattern.\n\n" + json.dumps(
        {"pattern": pattern, "accounts": account_ctx}, indent=2, default=str
    )

    def synth():
        return json.dumps({
            "intervention_id": "IV-" + "-".join(accounts_affected[:2]),
            "target_pattern": pattern.get("pattern"),
            "accounts_affected": accounts_affected,
            "root_cause_hypothesis": pattern.get("evidence"),
            "action_plan": [
                "Product: ship a same-week diagnostic on the reporting/export pipeline for affected accounts.",
                "CSM: proactive outreach within 3 business days referencing the specific export/dashboard issue on file.",
                "CSM: offer a live data-refresh walkthrough for the two lowest-health accounts in the cluster.",
                "Support: tag all related tickets to a single root-cause thread so fixes are communicated once, consistently.",
            ],
            "success_metric": "Open reporting/export tickets for affected accounts drop by >= 50% and active_users trend flips from declining to flat/growing within 2 weeks.",
            "measurement_date": "2 weeks from deployment (next biweekly cycle)",
            "owner": "Morgan Lee (Segment lead)",
        })

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: include all required JSON keys."
        text, in_tok, out_tok, source = llm.complete("claude-opus-4-7", SYSTEM_DESIGN, p, synth, max_tokens=700)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(
            parsed, ["intervention_id", "target_pattern", "accounts_affected", "action_plan", "success_metric"]
        )

    plan, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage6a_intervention_design", "Targeted intervention planning", "intervention_design",
        unit_id=plan.get("intervention_id", "unknown"), model_key=MODEL, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes="Biweekly cadence; triggered by a Stage 1b portfolio pattern.",
    )
    log.save_output(run_id, "stage6a_intervention_design", plan.get("intervention_id", "unknown"), plan)
    return plan


def _simulated_post_metrics(ds, accounts_affected):
    """Illustrative synthetic post-intervention snapshot (2 weeks later)."""
    out = {}
    for aid in accounts_affected:
        events = ds.usage_by_account.get(aid, [])
        if not events:
            continue
        baseline = events[-1]
        pre_active = int(baseline["active_users"])
        tickets_before = len([t for t in ds.tickets_by_account.get(aid, []) if t["current_status"] in ("open", "new")])
        # Deterministic, illustrative improvement scenario: assume the plan
        # recovers half the recent decline and closes most open tickets.
        first = events[0] if events else baseline
        decline = max(int(first["active_users"]) - pre_active, 0)
        post_active = pre_active + decline // 2
        tickets_after = max(tickets_before - 1, 0)
        out[aid] = {
            "pre_active_users": pre_active, "post_active_users": post_active,
            "pre_open_tickets": tickets_before, "post_open_tickets": tickets_after,
        }
    return out


def measure_intervention(ds, run_id, plan):
    accounts_affected = plan.get("accounts_affected", [])
    metrics = _simulated_post_metrics(ds, accounts_affected)
    prompt = "Assess whether this intervention worked.\n\n" + json.dumps(
        {"plan": plan, "post_metrics": metrics}, indent=2, default=str
    )

    def synth():
        improved = [aid for aid, m in metrics.items() if m["post_active_users"] > m["pre_active_users"] and m["post_open_tickets"] < m["pre_open_tickets"]]
        share = len(improved) / len(metrics) if metrics else 0
        if share >= 0.66:
            verdict = "worked"
        elif share >= 0.33:
            verdict = "partial"
        else:
            verdict = "did_not_work"
        return json.dumps({
            "intervention_id": plan.get("intervention_id"),
            "verdict": verdict,
            "evidence": f"{len(improved)}/{len(metrics)} affected accounts showed both a usage rebound and a drop in open tickets. Metrics: {metrics}",
            "recommendation": {
                "worked": "Scale the same playbook to any new accounts matching this pattern next cycle.",
                "partial": "Keep the playbook but add a live escalation call for accounts that did not rebound.",
                "did_not_work": "Abandon this playbook; convene Product/Support to re-diagnose root cause before next cycle.",
            }[verdict],
            "next_action": "Log outcome against the segment playbook library; feed into next biweekly pattern scan.",
        })

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: include all required JSON keys."
        text, in_tok, out_tok, source = llm.complete("claude-opus-4-7", SYSTEM_MEASURE, p, synth, max_tokens=500)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(parsed, ["intervention_id", "verdict", "evidence", "recommendation"])

    result, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage6b_intervention_measurement", "Targeted intervention planning", "intervention_measurement",
        unit_id=plan.get("intervention_id", "unknown"), model_key=MODEL, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes="Run at the following biweekly cycle against illustrative post-intervention metrics.",
    )
    log.save_output(run_id, "stage6b_intervention_measurement", plan.get("intervention_id", "unknown"), result)
    return result
