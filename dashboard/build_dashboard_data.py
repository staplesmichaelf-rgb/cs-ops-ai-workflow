#!/usr/bin/env python3
"""
Aggregates outputs/*.json, logs/token_usage_log.csv, and the Token Math
Workbook's own component/scenario data into one dashboard_data.json that
dashboard/index.html reads. Single source of truth: this script imports the
same ROWS / pricing / cadence constants used to build the .xlsx so the
dashboard numbers and the workbook numbers can never drift apart.

Run: python3 dashboard/build_dashboard_data.py   (after run_workflow.py)
"""

import csv
import json
import os
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "token_math"))

from src.data_loader import Dataset  # noqa: E402
import build_workbook as bw  # noqa: E402

OUTPUTS_DIR = os.path.join(ROOT, "outputs")
LOG_PATH = os.path.join(ROOT, "logs", "token_usage_log.csv")
OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard_data.json")

RUN_ORDER = ["run_01", "run_02", "run_03", "run_04", "run_05", "run_premium"]


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _iter_outputs(prefix):
    """Yields (run_id, unit_id, payload) for every outputs/<run>/<prefix>__<unit>.json, in RUN_ORDER."""
    for run_id in RUN_ORDER:
        run_dir = os.path.join(OUTPUTS_DIR, run_id)
        if not os.path.isdir(run_dir):
            continue
        for fname in sorted(os.listdir(run_dir)):
            if fname.startswith(prefix + "__") and fname.endswith(".json"):
                unit_id = fname[len(prefix) + 2 : -5]
                yield run_id, unit_id, _load_json(os.path.join(run_dir, fname))


def build_portfolio(ds):
    # Latest Stage-1a triage per account: take the last run that scored it.
    triage_by_account = {}
    for run_id, _unit, payload in _iter_outputs("stage1a_account_review"):
        for entry in payload.get("accounts", []):
            triage_by_account[entry["account_id"]] = entry

    accounts = []
    for aid, acct in ds.accounts.items():
        t = triage_by_account.get(aid, {})
        accounts.append({
            "account_id": aid,
            "account_name": acct["account_name"],
            "segment": acct["segment"],
            "contract_value": int(acct["contract_value"]),
            "renewal_date": acct["renewal_date"],
            "csm_owner": acct["csm_owner"],
            "current_health_score": int(acct["current_health_score"]),
            "previous_health_score": int(acct["previous_health_score"]),
            "product_usage_trend": acct["product_usage_trend"],
            "support_ticket_count_30d": int(acct["support_ticket_count_30d"]),
            "nps_score": int(acct["nps_score"]),
            "expansion_signal": acct["expansion_signal"],
            "notes": acct["notes"],
            "risk_tier": t.get("risk_tier", "unscored"),
            "primary_driver": t.get("primary_driver", ""),
            "expansion_flag": t.get("expansion_flag", False),
            "recommended_action": t.get("recommended_action", ""),
        })
    accounts.sort(key=lambda a: {"critical": 0, "watch": 1, "healthy": 2}.get(a["risk_tier"], 3))
    counts = defaultdict(int)
    for a in accounts:
        counts[a["risk_tier"]] += 1
    return {
        "accounts": accounts,
        "counts": dict(counts),
        "total_accounts": len(accounts),
        "target_scale": 750,
    }


def build_patterns():
    patterns = []
    summary = ""
    for run_id, _unit, payload in _iter_outputs("stage1b_portfolio_pattern"):
        patterns = payload.get("patterns", patterns)
        summary = payload.get("portfolio_summary", summary)
    return {"patterns": patterns, "summary": summary}


def build_priority_queue(ds):
    latest = None
    for run_id, _unit, payload in _iter_outputs("stage2_prioritization"):
        latest = (run_id, payload)
    if not latest:
        return {"ranked_queue": [], "narratives": []}
    run_id, payload = latest
    return {"as_of_run": run_id, "ranked_queue": payload["ranked_queue"], "narratives": payload["narratives"]}


def build_tickets(ds):
    by_id = {}
    for run_id, unit_id, payload in _iter_outputs("stage3_inbound_issue"):
        payload["_run_id"] = run_id
        by_id[unit_id] = payload
    tickets = []
    for ticket_id, payload in by_id.items():
        raw = next((t for t in ds.support_tickets if t["ticket_id"] == ticket_id), {})
        acct = ds.accounts.get(raw.get("account_id", ""), {})
        tickets.append({
            "ticket_id": ticket_id,
            "account_id": raw.get("account_id"),
            "account_name": acct.get("account_name"),
            "date_received": raw.get("date_received"),
            "issue_summary": raw.get("issue_summary"),
            "severity": raw.get("severity"),
            "customer_sentiment": raw.get("customer_sentiment"),
            "llm_route": payload.get("llm_route"),
            "final_route": payload.get("final_route"),
            "guardrail_overridden": payload.get("guardrail_overridden"),
            "guardrail_reason": payload.get("guardrail_reason"),
            "draft_reply": payload.get("triage", {}).get("draft_reply", ""),
            "escalation_packet": payload.get("escalation_packet"),
        })
    order = {"escalation": 0, "scheduled_follow_up": 1, "immediate_resolution": 2}
    tickets.sort(key=lambda t: order.get(t["final_route"], 3))
    return tickets


def build_offhours(ds):
    by_id = {}
    for run_id, unit_id, payload in _iter_outputs("stage8_offhours_escalation"):
        by_id[f"{run_id}:{unit_id}"] = payload
    events = []
    for key, payload in by_id.items():
        acct = ds.accounts.get(payload["account_id"], {})
        events.append({
            "account_id": payload["account_id"],
            "account_name": acct.get("account_name"),
            "drop_pct": payload["event"]["drop_pct"],
            "detected_at": payload["event"]["detected_at"],
            "final_route": payload["final_route"],
            "guardrail_reason": payload["guardrail_reason"],
            "escalation_packet": payload.get("escalation_packet"),
        })
    return events


def build_checkins(ds):
    prep_by_key = {}
    for run_id, unit_id, payload in _iter_outputs("stage4a_checkin_prep"):
        prep_by_key[(run_id, unit_id)] = payload
    checkins = []
    for run_id, unit_id, payload in _iter_outputs("stage4b_checkin_followup"):
        prep = prep_by_key.get((run_id, unit_id), {})
        raw = next((c for c in ds.scheduled_checkins if c["checkin_id"] == unit_id), {})
        acct = ds.accounts.get(raw.get("account_id", ""), {})
        checkins.append({
            "checkin_id": unit_id,
            "account_id": raw.get("account_id"),
            "account_name": acct.get("account_name"),
            "checkin_type": raw.get("checkin_type"),
            "priority": raw.get("priority"),
            "scheduled_date": raw.get("scheduled_date"),
            "topics_to_cover": raw.get("topics_to_cover"),
            "prep": prep,
            "intake_note": payload.get("intake_note"),
            "followup": payload.get("followup"),
            "continuity_check": payload.get("continuity_check"),
        })
    order = {"High": 0, "Medium": 1, "Low": 2}
    checkins.sort(key=lambda c: order.get(c["priority"], 3))
    return checkins


def build_quality_reviews(ds):
    reviews = []
    for run_id, unit_id, payload in _iter_outputs("stage5_quality_review"):
        raw = next((o for o in ds.junior_outputs if o["output_id"] == unit_id), {})
        acct = ds.accounts.get(raw.get("account_id", ""), {})
        reviews.append({
            "output_id": unit_id,
            "account_id": raw.get("account_id"),
            "account_name": acct.get("account_name"),
            "output_type": raw.get("output_type"),
            "draft_text": raw.get("draft_text"),
            "intended_customer_action": raw.get("intended_customer_action"),
            "review": payload.get("review"),
            "guardrail_overridden": payload.get("guardrail_overridden"),
            "correction": payload.get("correction"),
        })
    order = {"escalate_rewrite": 0, "route_for_correction": 1, "auto_approve": 2}
    reviews.sort(key=lambda r: order.get((r["review"] or {}).get("route"), 3))
    return reviews


def build_interventions():
    design = None
    measurement = None
    for run_id, unit_id, payload in _iter_outputs("stage6a_intervention_design"):
        design = payload
    for run_id, unit_id, payload in _iter_outputs("stage6b_intervention_measurement"):
        measurement = payload
    return {"design": design, "measurement": measurement}


def build_deep_dives(ds):
    dives = []
    for run_id, unit_id, payload in _iter_outputs("stage9_deep_dive"):
        acct = ds.accounts.get(unit_id, {})
        dives.append({"account_id": unit_id, "account_name": acct.get("account_name"), "review": payload})
    return dives


def build_eval_audit():
    audit = None
    for run_id, unit_id, payload in _iter_outputs("stage7b_weekly_eval_audit"):
        audit = payload
    memory = None
    for run_id, unit_id, payload in _iter_outputs("stage7a_memory_indexing"):
        memory = payload
    return {"audit": audit, "memory_index": memory}


def build_token_economics():
    stats = bw.load_measured_stats()
    model_key_lookup = {
        "account_review_batch": "Claude Haiku 4.5", "portfolio_pattern_scan": "Claude Sonnet 4.6",
        "priority_narrative": "Claude Haiku 4.5", "issue_triage": "Claude Haiku 4.5",
        "issue_escalation_draft": "Claude Sonnet 4.6", "checkin_prep": "Claude Sonnet 4.6",
        "checkin_followup_synthesis": "Claude Sonnet 4.6", "quality_review_firstpass": "Claude Haiku 4.5",
        "quality_review_correction": "Claude Sonnet 4.6", "intervention_design": "Claude Opus 4.7",
        "intervention_measurement": "Claude Opus 4.7", "memory_retrieval_indexing": "text-embedding-3-small",
        "weekly_eval_audit": "Claude Sonnet 4.6", "offhours_health_alert": "Claude Haiku 4.5",
        "offhours_escalation_draft": "Claude Sonnet 4.6", "weekly_full_context_deep_dive": "Claude Opus 4.7",
    }

    components = []
    lean_total = 0.0
    premium_total = 0.0
    for d in bw.ROWS:
        model = model_key_lookup[d["component"]]
        in_price, out_price, _cached = bw.PRICING[model]
        factor = bw.CADENCE_FACTOR[d["cadence"]]
        base = d["tin"] / 1e6 * in_price + d["tout"] / 1e6 * out_price
        adjusted = base * (1 + d["retry"]) * d["qa"]
        per_cadence = adjusted * d["runs"]
        annual = per_cadence * factor
        if d["tier"] == "Lean":
            lean_total += annual
        else:
            premium_total += annual
        measured = stats.get(d["component"], {}).get("avg_cost")
        components.append({
            "tier": d["tier"], "component": d["component"], "area": d["area"], "trigger": d["trigger"],
            "runs_per_cadence": d["runs"], "cadence": d["cadence"], "model": model,
            "avg_input_tokens": d["tin"], "avg_output_tokens": d["tout"],
            "retry_rate": d["retry"], "qa_multiplier": d["qa"],
            "base_cost_per_run": round(base, 6), "adjusted_cost_per_run": round(adjusted, 6),
            "annual_cost": round(annual, 2),
            "measured_avg_cost_per_run": round(measured, 6) if measured is not None else None,
            "measured_sample_size": stats.get(d["component"], {}).get("n", 0),
            "notes": d["notes"],
        })

    budget = 50000
    recommended_total = lean_total + premium_total
    breakeven_accounts = 750 * (budget / recommended_total)

    scenarios = [
        {"name": "Lean-only (no Premium tier deployed)", "cost": lean_total,
         "recommended": "Yes -- minimum viable"},
        {"name": "Recommended (Lean + weekly Premium deep-dive, 750 accounts)", "cost": recommended_total,
         "recommended": "Yes -- this is the redone Base Case"},
        {"name": "Scaled portfolio (5x growth, ~3,750 accounts, same richness)", "cost": recommended_total * 5,
         "recommended": "Yes -- shows headroom"},
        {"name": "Maximum defensible richness (daily cadence + 1.5x context, 750 accounts)",
         "cost": lean_total + premium_total * 5 * 1.5, "recommended": "Marginal -- diminishing returns"},
        {"name": "NOT RECOMMENDED: force ~88% budget utilization (twice-daily + 1.5x context)",
         "cost": lean_total + premium_total * 10 * 1.5, "recommended": "No -- included only to show the ceiling"},
        {"name": "Incident stress case (Lean tier only: ticket/escalation surge)",
         "cost": lean_total * 2.5 * 1.3 * 1.15 * 1.4 + premium_total,
         "recommended": "Yes -- contingency, not steady-state"},
        {"name": "Optimized (prompt caching + lower retry, Recommended design)",
         "cost": recommended_total * 0.75 * 0.85, "recommended": "Yes -- efficiency lever"},
    ]
    for s in scenarios:
        s["cost"] = round(s["cost"], 2)
        s["utilization"] = round(s["cost"] / budget, 4)

    log_rows = list(csv.DictReader(open(LOG_PATH))) if os.path.exists(LOG_PATH) else []
    by_stage = defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost": 0.0})
    for r in log_rows:
        s = by_stage[r["operating_area"]]
        s["calls"] += 1
        s["input_tokens"] += int(r["input_tokens"])
        s["output_tokens"] += int(r["output_tokens"])
        s["cost"] += float(r["cost_usd"])
    by_stage_out = {k: {**v, "cost": round(v["cost"], 6)} for k, v in by_stage.items()}

    return {
        "budget": budget,
        "lean_total": round(lean_total, 2),
        "premium_total": round(premium_total, 2),
        "recommended_total": round(recommended_total, 2),
        "utilization": round(recommended_total / budget, 4),
        "remaining_budget": round(budget - recommended_total, 2),
        "breakeven_accounts": round(breakeven_accounts),
        "headroom_multiple": round(breakeven_accounts / 750, 2),
        "components": components,
        "scenarios": scenarios,
        "log_total_calls": len(log_rows),
        "log_by_stage": by_stage_out,
    }


def main():
    ds = Dataset()

    run_summaries = []
    agg_path = os.path.join(OUTPUTS_DIR, "_aggregate", "all_run_summaries__summary.json")
    if os.path.exists(agg_path):
        run_summaries = _load_json(agg_path)

    data = {
        "portfolio": build_portfolio(ds),
        "patterns": build_patterns(),
        "priority_queue": build_priority_queue(ds),
        "tickets": build_tickets(ds),
        "offhours_events": build_offhours(ds),
        "checkins": build_checkins(ds),
        "quality_reviews": build_quality_reviews(ds),
        "interventions": build_interventions(),
        "deep_dives": build_deep_dives(ds),
        "eval_and_memory": build_eval_audit(),
        "token_economics": build_token_economics(),
        "run_summaries": run_summaries,
    }

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
    print(f"Wrote {OUT_PATH}")

    # Also bake the data directly into a self-contained index.html so it opens
    # via plain file:// double-click with no local server required (fetch()
    # of a local JSON file is blocked by browser CORS rules under file://).
    # The embed sits inside the page's executable <script> block (not a
    # separate DOM element read via getElementById), so it is available the
    # instant load() runs -- no dependence on parse/DOM-ready ordering.
    template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "template.html")
    index_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    with open(template_path, encoding="utf-8") as f:
        template = f.read()
    # Escape "</" so no data string (e.g. a draft_text field) can prematurely
    # close the surrounding <script> tag when the browser's HTML parser scans
    # for the literal "</script" sequence.
    json_str = json.dumps(data, default=str).replace("</", "<\\/")
    embedded = template.replace("/*__EMBEDDED_DASHBOARD_DATA__*/null", json_str)
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(embedded)
    print(f"Wrote self-contained {index_path} (double-click to open, no server needed)")


if __name__ == "__main__":
    main()
