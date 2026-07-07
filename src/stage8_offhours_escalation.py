"""
24/7 responsiveness: off-hours account-health alerting.

This is distinct from Stage 3 (frontline-reported tickets): it is the system
noticing an account-health change itself -- e.g. a sharp usage drop between
two usage_events.csv snapshots -- at any hour, with no human having filed a
ticket yet. Reuses the Stage 3 Haiku triage / Sonnet escalation-drafting
prompts and the same deterministic routing guardrail, because the routing
decision (immediate/scheduled/escalation) is the same policy problem; only
the trigger source differs (health-change monitor vs. frontline ticket).
"""

import json

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log
from .stage3_inbound_issues import SYSTEM_3A, SYSTEM_3B, _synth_escalation

MODEL_A = "claude-haiku-4.5"
MODEL_B = "claude-sonnet-4.6"


def detect_offhours_health_events(ds, drop_threshold=0.15):
    """Flags accounts whose active_users dropped >= drop_threshold between
    their first and latest usage_events.csv snapshot -- stand-in for a
    continuous 24/7 monitor firing an alert the moment it sees the drop,
    regardless of business hours."""
    events = []
    for aid, rows in ds.usage_by_account.items():
        if len(rows) < 2:
            continue
        first, last = rows[0], rows[-1]
        first_n, last_n = int(first["active_users"]), int(last["active_users"])
        if first_n == 0:
            continue
        drop = (first_n - last_n) / first_n
        if drop >= drop_threshold:
            events.append({
                "account_id": aid, "drop_pct": round(drop * 100, 1),
                "first_active_users": first_n, "last_active_users": last_n,
                "detected_at": "2026-04-27T02:14:00Z",  # illustrative off-hours timestamp
            })
    return events


def _as_pseudo_ticket(event, acct):
    return {
        "ticket_id": f"ALERT-{event['account_id']}",
        "account_id": event["account_id"],
        "date_received": event["detected_at"],
        "issue_summary": f"Automated health monitor detected a {event['drop_pct']}% active-user drop (off-hours)",
        "severity": "High" if event["drop_pct"] >= 25 else "Medium",
        "customer_sentiment": "unknown",
        "frontline_notes": f"No human-filed ticket; system-detected usage decline from {event['first_active_users']} to {event['last_active_users']} active users.",
        "current_status": "new",
    }


def process_offhours_event(ds, run_id, event):
    aid = event["account_id"]
    acct = ds.accounts[aid]
    pseudo_ticket = _as_pseudo_ticket(event, acct)
    ctx = {"health_event": event, "account": acct}
    prompt = "Triage this off-hours account-health alert.\n\n" + json.dumps(ctx, indent=2, default=str)

    def synth():
        route = "escalation" if pseudo_ticket["severity"] == "High" else "scheduled_follow_up"
        return json.dumps({
            "ticket_id": pseudo_ticket["ticket_id"], "route": route,
            "rationale": f"Off-hours usage drop of {event['drop_pct']}% detected for {acct['account_name']}.",
            "draft_reply": "",
        })

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: return well-formed JSON with all required keys."
        text, in_tok, out_tok, source = llm.complete("claude-haiku-4-5", SYSTEM_3A, p, synth, max_tokens=250)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(parsed, ["ticket_id", "route", "rationale"])

    triage, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage8a_offhours_triage", "24/7 responsiveness / escalation", "offhours_health_alert",
        unit_id=aid, model_key=MODEL_A, input_tokens=meta["input_tokens"], output_tokens=meta["output_tokens"],
        source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes="Event-driven, any hour; triggered by usage_events.csv monitor, not a human-filed ticket.",
    )

    guardrail = ec.apply_routing_guardrail(acct, pseudo_ticket, triage.get("route", "scheduled_follow_up"))
    final_route = guardrail["final_route"]

    escalation_packet = None
    if final_route == "escalation":
        prompt_b = "Produce the escalation packet.\n\n" + json.dumps(ctx, indent=2, default=str)

        def synth_b():
            return json.loads(_synth_escalation(pseudo_ticket, acct, ds.last_call_note(aid)))

        def attempt_fn_b(attempt_no):
            p = prompt_b if attempt_no == 1 else prompt_b + "\n\nREMINDER: return well-formed JSON with all required keys."
            text, in_tok, out_tok, source = llm.complete(
                "claude-sonnet-4-6", SYSTEM_3B, p, lambda: json.dumps(synth_b()), max_tokens=500
            )
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = {}
            return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

        def validate_fn_b(parsed):
            return ec.validate_schema(parsed, ["ticket_id", "root_cause_hypothesis", "recommended_resolution_path"])

        escalation_packet, meta_b, attempts_b, ok_b, missing_b = ec.with_retry(attempt_fn_b, validate_fn_b, max_attempts=2)

        log.log_call(
            run_id, "stage8b_offhours_escalation", "24/7 responsiveness / escalation", "offhours_escalation_draft",
            unit_id=aid, model_key=MODEL_B, input_tokens=meta_b["input_tokens"], output_tokens=meta_b["output_tokens"],
            source=meta_b["source"], attempt=attempts_b, retried=(attempts_b > 1),
            eval_result="pass" if ok_b else f"fail:{missing_b}",
            notes="Only run when final (post-guardrail) route is escalation.",
        )

    result = {
        "account_id": aid, "event": event, "llm_route": triage.get("route"),
        "final_route": final_route, "guardrail_overridden": guardrail["overridden"],
        "guardrail_reason": guardrail["reason"], "escalation_packet": escalation_packet,
    }
    log.save_output(run_id, "stage8_offhours_escalation", aid, result)
    return result


def run_offhours_monitor(ds, run_id, max_events=2):
    events = detect_offhours_health_events(ds)
    return [process_offhours_event(ds, run_id, e) for e in events[:max_events]]
