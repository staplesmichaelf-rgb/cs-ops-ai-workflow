"""
Stage 1: Daily account review (monitoring + portfolio pattern detection).

Two components, matching two rows in the token math workbook:

  1a. account_review_batch   - Haiku 4.5, one call per batch of accounts.
      High volume, low complexity: structured extraction + risk tiering off
      account/usage/ticket fields. This is the "Account monitoring" operating
      area.
  1b. portfolio_pattern_scan - Sonnet 4.6, one call per business day.
      Takes the batch outputs and looks for cross-account patterns worth a
      manager's attention (e.g. a shared root cause hitting a segment).

At 750 accounts and a batch size of 25, stage 1a is 30 calls/business day.
This demo runs the full 18-account sample as a single batch and documents
the batch-size assumption in Candidate Assumptions.
"""

import json
from datetime import date

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL_1A = "claude-haiku-4.5"
MODEL_1B = "claude-sonnet-4.6"

BATCH_SIZE_ASSUMPTION = 25  # accounts per Stage-1a call at full 750-account scale

SYSTEM_1A = """You are a customer success operations analyst for a B2B SaaS company.
You review a batch of account health records and output a structured JSON risk triage.
For each account, decide:
- risk_tier: "critical" | "watch" | "healthy"
- primary_driver: one short phrase citing the specific signal driving the tier
- expansion_flag: true/false, true only if there is a credible upsell signal
- recommended_action: one concrete next step for the CSM
Respond with ONLY a JSON object: {"accounts": [{"account_id":..., "risk_tier":..., "primary_driver":..., "expansion_flag":..., "recommended_action":..., "confidence": 0-1}, ...]}
Be terse. Do not restate the input data back at length."""

SYSTEM_1B = """You are a senior customer success operations lead.
You receive a portfolio-wide account risk triage (output of a daily batch scan) and must
identify PATTERNS across accounts -- not repeat individual account statuses.
Look for: shared root causes across 2+ accounts, segment-level trends, and clusters that
justify a coordinated intervention rather than one-off account work.
Respond with ONLY a JSON object:
{"patterns": [{"pattern": ..., "accounts_affected": [...], "evidence": ..., "suggested_next_step": ...}],
 "portfolio_summary": "2-3 sentence executive summary"}"""


def build_account_snapshot(ds, account_id):
    a = ds.accounts[account_id]
    usage = ds.latest_usage(account_id) or {}
    tickets = ds.tickets_by_account.get(account_id, [])
    open_tickets = [t for t in tickets if t["current_status"] in ("open", "new")]
    return {
        "account_id": account_id,
        "account_name": a["account_name"],
        "segment": a["segment"],
        "contract_value": a["contract_value"],
        "renewal_date": a["renewal_date"],
        "csm_owner": a["csm_owner"],
        "current_health_score": a["current_health_score"],
        "previous_health_score": a["previous_health_score"],
        "product_usage_trend": a["product_usage_trend"],
        "support_ticket_count_30d": a["support_ticket_count_30d"],
        "open_ticket_count": len(open_tickets),
        "nps_score": a["nps_score"],
        "expansion_signal": a["expansion_signal"],
        "notes": a["notes"],
        "latest_usage_trend": usage.get("usage_trend", "unknown"),
        "latest_notable_change": usage.get("notable_change", ""),
    }


def _infer_risk_tier(snap):
    health = int(snap["current_health_score"])
    prev = int(snap["previous_health_score"])
    trend = snap["product_usage_trend"]
    open_tix = snap["open_ticket_count"]
    drop = prev - health

    if health < 55 or (trend == "declining" and (open_tix >= 2 or drop >= 15)):
        tier = "critical"
    elif health < 76 or trend == "declining" or open_tix >= 2:
        tier = "watch"
    else:
        tier = "healthy"

    if drop >= 15:
        driver = f"Health score dropped {drop} pts ({prev}->{health})"
    elif trend == "declining":
        driver = f"Usage trend declining: {snap['latest_notable_change'] or 'lower engagement'}"
    elif open_tix >= 2:
        driver = f"{open_tix} open support tickets in last 30d"
    elif snap["expansion_signal"] == "high":
        driver = "Strong health + high expansion signal"
    else:
        driver = "Stable health, no material risk signal"

    expansion_flag = snap["expansion_signal"] in ("high",) and trend != "declining" and int(snap["nps_score"]) >= 7

    if tier == "critical":
        action = f"CSM {snap['csm_owner']}: schedule urgent check-in before {snap['renewal_date']}; address {driver.lower()}"
    elif tier == "watch":
        action = f"CSM {snap['csm_owner']}: proactive outreach this week re: {driver.lower()}"
    elif expansion_flag:
        action = f"CSM {snap['csm_owner']}: prep expansion conversation ({snap['expansion_signal']} signal)"
    else:
        action = "No action needed; continue standard cadence"

    confidence = 0.9 if tier in ("critical", "healthy") else 0.75
    return {
        "account_id": snap["account_id"],
        "risk_tier": tier,
        "primary_driver": driver,
        "expansion_flag": expansion_flag,
        "recommended_action": action,
        "confidence": confidence,
    }


def run_account_review_batch(ds, run_id, account_ids):
    snapshots = [build_account_snapshot(ds, aid) for aid in account_ids]
    prompt = (
        "Review this batch of account health records and return the JSON triage.\n\n"
        + json.dumps(snapshots, indent=2)
    )

    def synth():
        return json.dumps({"accounts": [_infer_risk_tier(s) for s in snapshots]}, indent=2)

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: return well-formed JSON with ALL required keys for EVERY account."
        text, in_tok, out_tok, source = llm.complete(
            "claude-haiku-4-5", SYSTEM_1A, p, synth, max_tokens=2000
        )
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        accounts = parsed.get("accounts", []) if isinstance(parsed, dict) else []
        if len(accounts) != len(snapshots):
            return False, ["accounts:count_mismatch"]
        for entry in accounts:
            ok, missing = ec.validate_schema(
                entry, ["account_id", "risk_tier", "primary_driver", "expansion_flag", "recommended_action"]
            )
            if not ok:
                return False, missing
        return True, []

    result, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage1a_account_review", "Account monitoring", "account_review_batch",
        unit_id=f"batch_{len(account_ids)}_accounts",
        model_key=MODEL_1A, input_tokens=meta["input_tokens"], output_tokens=meta["output_tokens"],
        source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes=f"batch_size={len(account_ids)}; full-scale batch assumption={BATCH_SIZE_ASSUMPTION}",
    )
    log.save_output(run_id, "stage1a_account_review", "batch", result)
    return result


def run_portfolio_pattern_scan(ds, run_id, triage_result):
    accounts_ctx = triage_result.get("accounts", [])
    tickets_ctx = [
        {"account_id": t["account_id"], "issue_summary": t["issue_summary"], "severity": t["severity"]}
        for t in ds.support_tickets
    ]
    prompt = (
        "Here is today's account risk triage output and the current open support ticket list. "
        "Identify cross-account patterns.\n\nTRIAGE:\n"
        + json.dumps(accounts_ctx, indent=2)
        + "\n\nTICKETS:\n"
        + json.dumps(tickets_ctx, indent=2)
    )

    def synth():
        critical = [a for a in accounts_ctx if a.get("risk_tier") == "critical"]
        declining_drivers = [a for a in accounts_ctx if "declining" in a.get("primary_driver", "").lower() or "dropped" in a.get("primary_driver", "").lower()]
        patterns = []
        reporting_hits = [t["account_id"] for t in tickets_ctx if "dashboard" in t["issue_summary"].lower() or "report" in t["issue_summary"].lower() or "usage dashboard" in t["issue_summary"].lower()]
        if len(reporting_hits) >= 2:
            patterns.append({
                "pattern": "Reporting/dashboard adoption complaints clustering across Mid-Market accounts",
                "accounts_affected": reporting_hits,
                "evidence": f"{len(reporting_hits)} accounts opened tickets referencing dashboard/reporting/export issues in the last 30 days, matching declining usage trend on the same accounts.",
                "suggested_next_step": "Escalate to Product for a reporting-module root-cause review; queue a segment-level intervention (see Stage 6).",
            })
        integration_hits = [t["account_id"] for t in tickets_ctx if "integration" in t["issue_summary"].lower() or "sync" in t["issue_summary"].lower()]
        if len(integration_hits) >= 2:
            patterns.append({
                "pattern": "Integration/sync reliability complaints concentrated in Enterprise accounts",
                "accounts_affected": integration_hits,
                "evidence": f"{len(integration_hits)} Enterprise-segment accounts reported integration or sync failures; overlaps with declining/flat usage trend and elevated ticket counts.",
                "suggested_next_step": "Escalate to Engineering with account list; consider proactive status communication to affected Enterprise accounts before it affects renewals.",
            })
        n_critical = len(critical)
        summary = (
            f"{n_critical} of {len(accounts_ctx)} reviewed accounts are in critical risk tier today. "
            f"{len(patterns)} portfolio-level pattern(s) detected requiring coordinated action beyond individual CSM outreach. "
            "Recommend prioritizing the reporting/export and integration-reliability clusters for the next intervention cycle."
        )
        return json.dumps({"patterns": patterns, "portfolio_summary": summary}, indent=2)

    text, in_tok, out_tok, source = llm.complete("claude-sonnet-4-6", SYSTEM_1B, prompt, synth, max_tokens=900)
    try:
        parsed = json.loads(text)
        ok, missing = True, []
    except json.JSONDecodeError:
        parsed, ok, missing = {}, False, ["json_parse_error"]

    log.log_call(
        run_id, "stage1b_portfolio_pattern", "Account monitoring", "portfolio_pattern_scan",
        unit_id="daily_scan", model_key=MODEL_1B, input_tokens=in_tok, output_tokens=out_tok,
        source=source, attempt=1, retried=False,
        eval_result="pass" if ok else f"fail:{missing}",
        notes="1 call/business day synthesizing the day's Stage 1a batch output(s).",
    )
    log.save_output(run_id, "stage1b_portfolio_pattern", "daily", parsed)
    return parsed
