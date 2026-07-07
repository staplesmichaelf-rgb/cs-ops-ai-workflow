"""
Stage 3: Inbound issue handling (24/7 intake -> route -> resolve/escalate).

Two components:

  3a. issue_triage           - Haiku 4.5, EVERY ticket. Classifies route
      (immediate_resolution / scheduled_follow_up / escalation) and, for
      immediate_resolution, drafts the customer-facing reply directly.
      This runs the instant a ticket arrives, any hour -- there is no
      business-day gate here, which is how 24/7 intake is modeled.

  3b. issue_escalation_draft - Sonnet 4.6, only for tickets whose FINAL route
      (after the deterministic guardrail in eval_checks.py) is "escalation".
      Produces a structured escalation packet for a human CSM/manager:
      root cause hypothesis, urgency justification, and a recommended
      resolution path. Higher-complexity reasoning => stronger model, applied
      only to the subset that needs it (cost discipline).

The guardrail in eval_checks.apply_routing_guardrail can only escalate a
route the model proposed, never soften it, and always overrides on
high-value + high-severity + negative-sentiment combinations or risk
keyword hits -- this is the routing/escalation safety net.
"""

import json

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL_3A = "claude-haiku-4.5"
MODEL_3B = "claude-sonnet-4.6"

SYSTEM_3A = """You are a customer success triage agent operating 24/7.
You receive one inbound support ticket plus account context. Decide the route:
- "immediate_resolution": low complexity, you can draft the customer reply yourself
- "scheduled_follow_up": needs CSM personal attention but is not urgent/high-risk
- "escalation": needs manager/specialist involvement (technical blocker, executive escalation,
  renewal-at-risk, or repeated unresolved issue)
If route is "immediate_resolution", also draft the customer-facing reply (concise, specific,
references the actual issue, gives a timeframe).
Respond with ONLY JSON:
{"ticket_id":..., "route": "immediate_resolution|scheduled_follow_up|escalation",
 "rationale":..., "draft_reply": "" or the reply text}"""

SYSTEM_3B = """You are a senior customer success escalation specialist.
You receive a ticket that has been routed to escalation. Produce a structured escalation packet
for the account's CSM and manager.
Respond with ONLY JSON:
{"ticket_id":..., "root_cause_hypothesis":..., "urgency_justification":...,
 "recommended_resolution_path":..., "suggested_owner": "CSM|Manager|Engineering|Product",
 "customer_holding_message": "short message CSM can send now while the fix is in progress"}"""


def _build_ticket_context(ds, ticket):
    aid = ticket["account_id"]
    acct = ds.accounts.get(aid, {})
    last_note = ds.last_call_note(aid)
    return {"ticket": ticket, "account": acct, "last_call_note": last_note}


def _synth_triage(ticket, acct):
    severity = ticket["severity"]
    sentiment = ticket["customer_sentiment"]
    summary = ticket["issue_summary"].lower()
    keyword_hit = any(k in summary for k in ("sso", "blocked", "integration", "sync", "stopped using"))

    if severity == "High" or keyword_hit:
        route = "escalation" if (severity == "High" and sentiment in ("frustrated", "negative", "concerned")) else "scheduled_follow_up"
    elif severity == "Medium":
        route = "scheduled_follow_up"
    else:
        route = "immediate_resolution"

    rationale = f"severity={severity}, sentiment={sentiment}, issue='{ticket['issue_summary']}'"
    draft_reply = ""
    if route == "immediate_resolution":
        draft_reply = (
            f"Hi team, thanks for flagging this -- {ticket['issue_summary'][0].lower()}{ticket['issue_summary'][1:]}. "
            f"{ticket['frontline_notes']} We'll follow up with next steps within 2 business days."
        )
    return json.dumps({
        "ticket_id": ticket["ticket_id"], "route": route, "rationale": rationale, "draft_reply": draft_reply,
    })


def _synth_escalation(ticket, acct, last_note):
    followups = last_note.get("follow_up_items", "") if last_note else "None on file"
    return json.dumps({
        "ticket_id": ticket["ticket_id"],
        "root_cause_hypothesis": f"Likely continuation of prior issue: {ticket['frontline_notes']}",
        "urgency_justification": f"{ticket['severity']} severity, {ticket['customer_sentiment']} sentiment, account contract value ${acct.get('contract_value','?')}; prior open follow-up: {followups}",
        "recommended_resolution_path": f"Engage {'Engineering' if 'sso' in ticket['issue_summary'].lower() or 'sync' in ticket['issue_summary'].lower() else 'CSM + Manager'} within 24 hours; confirm root cause and commit to a dated fix.",
        "suggested_owner": "Engineering" if any(k in ticket["issue_summary"].lower() for k in ("sso", "sync", "integration")) else "Manager",
        "customer_holding_message": f"We understand the urgency on '{ticket['issue_summary']}' and have escalated internally; you'll have a concrete update within 24 hours.",
    })


def process_ticket(ds, run_id, ticket):
    ctx = _build_ticket_context(ds, ticket)
    acct = ctx["account"]
    prompt = "Triage this inbound ticket.\n\n" + json.dumps(ctx, indent=2, default=str)

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: return well-formed JSON with all required keys."
        text, in_tok, out_tok, source = llm.complete(
            "claude-haiku-4-5", SYSTEM_3A, p, lambda: _synth_triage(ticket, acct), max_tokens=300
        )
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(parsed, ["ticket_id", "route", "rationale"])

    triage, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage3a_issue_triage", "Inbound issue handling", "issue_triage",
        unit_id=ticket["ticket_id"], model_key=MODEL_3A, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes="24/7 event-driven; runs immediately on ticket arrival, any hour.",
    )

    llm_route = triage.get("route", "scheduled_follow_up")
    guardrail = ec.apply_routing_guardrail(acct, ticket, llm_route)
    final_route = guardrail["final_route"]

    escalation_packet = None
    if final_route == "escalation":
        prompt_b = "Produce the escalation packet.\n\n" + json.dumps(ctx, indent=2, default=str)

        def attempt_fn_b(attempt_no):
            p = prompt_b if attempt_no == 1 else prompt_b + "\n\nREMINDER: return well-formed JSON with all required keys."
            text, in_tok, out_tok, source = llm.complete(
                "claude-sonnet-4-6", SYSTEM_3B, p,
                lambda: _synth_escalation(ticket, acct, ctx["last_call_note"]), max_tokens=500
            )
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = {}
            return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

        def validate_fn_b(parsed):
            return ec.validate_schema(
                parsed, ["ticket_id", "root_cause_hypothesis", "recommended_resolution_path", "suggested_owner"]
            )

        escalation_packet, meta_b, attempts_b, ok_b, missing_b = ec.with_retry(attempt_fn_b, validate_fn_b, max_attempts=2)

        log.log_call(
            run_id, "stage3b_issue_escalation", "Inbound issue handling", "issue_escalation_draft",
            unit_id=ticket["ticket_id"], model_key=MODEL_3B, input_tokens=meta_b["input_tokens"],
            output_tokens=meta_b["output_tokens"], source=meta_b["source"], attempt=attempts_b, retried=(attempts_b > 1),
            eval_result="pass" if ok_b else f"fail:{missing_b}",
            notes="Only run for tickets whose final route (post-guardrail) is escalation.",
        )

    result = {
        "ticket_id": ticket["ticket_id"],
        "llm_route": llm_route,
        "final_route": final_route,
        "guardrail_overridden": guardrail["overridden"],
        "guardrail_reason": guardrail["reason"],
        "triage": triage,
        "escalation_packet": escalation_packet,
    }
    log.save_output(run_id, "stage3_inbound_issue", ticket["ticket_id"], result)
    return result


def run_inbound_issues(ds, run_id, tickets=None):
    tickets = tickets if tickets is not None else ds.support_tickets
    return [process_ticket(ds, run_id, t) for t in tickets]
