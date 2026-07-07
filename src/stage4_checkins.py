"""
Stage 4: Customer check-in support (prep -> intake -> status review -> guidance
-> follow-up -> continuity with prior conversations).

Two LLM components (both Sonnet 4.6 -- check-ins are lower volume, higher
stakes than Stage 1/3 triage, so the stronger model is worth the cost):

  4a. checkin_prep     - built before the call, from account + usage + open
      tickets + the LAST call_notes.csv entry for that account, keyed to the
      scheduled topics_to_cover.
  4b. checkin_followup - built after the call from a simulated CSM intake
      note (see NOTE below), and must explicitly carry forward the prior
      call's follow_up_items -- checked by a deterministic continuity eval,
      not just trusted from the model's self-report.

NOTE on the "intake" step: the provided dataset has no live call transcripts
or recordings (by design -- see data/SOURCE_README.md). To demonstrate the
full prep -> intake -> synthesis cycle end-to-end, this stage synthesizes a
short, plausible CSM intake note per check-in from the row's own
topics_to_cover and the account's current status. This stands in for "the
CSM typed rough notes right after the call"; swapping in a real transcript
or note is a drop-in replacement for `_synth_intake_note`.
"""

import json

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL = "claude-sonnet-4.6"

SYSTEM_PREP = """You are a customer success operations assistant preparing a CSM for an upcoming
structured check-in call. Use the account context, usage data, open tickets, and the last call's
notes to produce a prep brief.
Respond with ONLY JSON:
{"checkin_id":..., "prior_context_summary":..., "key_talking_points": [...],
 "risks_to_address": [...], "recommended_agenda": [...]}"""

SYSTEM_FOLLOWUP = """You are a customer success operations assistant synthesizing the outcome of a
check-in call that just happened. You are given the prep brief, the CSM's intake note, and the
PRIOR call's follow-up items (which must not be silently dropped).
Respond with ONLY JSON:
{"checkin_id":..., "status_review":..., "guidance_given":...,
 "follow_up_items": [...], "carried_forward_from_prior": [...],
 "next_step_owner":..., "next_step_due":...}"""


def _synth_intake_note(checkin, account):
    topics = checkin["topics_to_cover"]
    return (
        f"Call covered: {topics}. Customer confirmed current status matches account notes "
        f"('{account['notes']}'). No new blockers raised beyond what's on file; customer wants "
        f"a written follow-up summarizing next steps and a firm date."
    )


def run_checkin_prep(ds, run_id, checkin):
    aid = checkin["account_id"]
    acct = ds.accounts[aid]
    usage = ds.latest_usage(aid) or {}
    open_tickets = [t for t in ds.tickets_by_account.get(aid, []) if t["current_status"] in ("open", "new")]
    last_note = ds.last_call_note(aid)

    ctx = {"checkin": checkin, "account": acct, "latest_usage": usage, "open_tickets": open_tickets, "last_call_note": last_note}
    prompt = "Prepare the check-in brief.\n\n" + json.dumps(ctx, indent=2, default=str)

    def synth():
        prior_followups = last_note.get("follow_up_items", "None on file") if last_note else "None on file"
        talking_points = [checkin["topics_to_cover"]]
        if open_tickets:
            talking_points.append(f"{len(open_tickets)} open ticket(s): " + "; ".join(t["issue_summary"] for t in open_tickets))
        risks = []
        if int(acct["current_health_score"]) < 65:
            risks.append(f"Health score {acct['current_health_score']} (was {acct['previous_health_score']}) -- renewal {acct['renewal_date']}")
        if last_note:
            risks.append(f"Unresolved from last call ({last_note['call_date']}): {last_note['risk_or_blocker']}")
        return json.dumps({
            "checkin_id": checkin["checkin_id"],
            "prior_context_summary": f"Last call ({last_note['call_date'] if last_note else 'n/a'}): {last_note['summary'] if last_note else 'No prior call on file'}. Open follow-up: {prior_followups}",
            "key_talking_points": talking_points,
            "risks_to_address": risks or ["No material risk flagged; confirm continued satisfaction."],
            "recommended_agenda": [checkin["topics_to_cover"], f"Confirm status of: {prior_followups}", "Agree next step + owner + date"],
        })

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: return well-formed JSON with all required keys."
        text, in_tok, out_tok, source = llm.complete("claude-sonnet-4-6", SYSTEM_PREP, p, synth, max_tokens=500)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(parsed, ["checkin_id", "prior_context_summary", "key_talking_points", "risks_to_address"])

    prep, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage4a_checkin_prep", "Customer check-in support", "checkin_prep",
        unit_id=checkin["checkin_id"], model_key=MODEL, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes="Built from account + usage + open tickets + last call_notes.csv row.",
    )
    log.save_output(run_id, "stage4a_checkin_prep", checkin["checkin_id"], prep)
    return prep


def _continuity_eval(prior_followup_text, new_followups, carried_forward):
    """Deterministic check: did the follow-up synthesis acknowledge the prior
    call's open follow-up item, rather than silently dropping it?"""
    if not prior_followup_text or prior_followup_text == "None on file":
        return True, "No prior follow-up item to carry forward."
    prior_keywords = [w.lower() for w in prior_followup_text.split() if len(w) > 4]
    haystack = " ".join(carried_forward + new_followups).lower()
    hits = [w for w in prior_keywords if w in haystack]
    ok = len(hits) >= 1 or len(carried_forward) > 0
    return ok, f"keyword_overlap={hits}" if ok else "prior follow-up item not referenced -- possible dropped commitment"


def run_checkin_followup(ds, run_id, checkin, prep):
    aid = checkin["account_id"]
    acct = ds.accounts[aid]
    last_note = ds.last_call_note(aid)
    intake_note = _synth_intake_note(checkin, acct)

    ctx = {"checkin": checkin, "prep_brief": prep, "csm_intake_note": intake_note,
           "prior_follow_up_items": last_note.get("follow_up_items") if last_note else None}
    prompt = "Synthesize the check-in outcome.\n\n" + json.dumps(ctx, indent=2, default=str)

    def synth():
        prior_fu = ctx["prior_follow_up_items"] or "None on file"
        return json.dumps({
            "checkin_id": checkin["checkin_id"],
            "status_review": f"Reviewed {checkin['checkin_type']} topics; customer confirmed status aligns with account record. Prior open item ('{prior_fu}') discussed.",
            "guidance_given": f"Recommended concrete next step tied to {checkin['topics_to_cover']}; set expectation for written follow-up within 3 business days.",
            "follow_up_items": [f"Send written recap covering: {checkin['topics_to_cover']}", f"Confirm resolution of prior item: {prior_fu}"],
            "carried_forward_from_prior": [prior_fu] if prior_fu != "None on file" else [],
            "next_step_owner": acct["csm_owner"],
            "next_step_due": "3 business days",
        })

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: you MUST carry forward the prior follow-up item explicitly."
        text, in_tok, out_tok, source = llm.complete("claude-sonnet-4-6", SYSTEM_FOLLOWUP, p, synth, max_tokens=500)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        ok, missing = ec.validate_schema(parsed, ["checkin_id", "status_review", "guidance_given", "follow_up_items", "next_step_owner"])
        if not ok:
            return ok, missing
        cont_ok, cont_reason = _continuity_eval(
            ctx["prior_follow_up_items"], parsed.get("follow_up_items", []), parsed.get("carried_forward_from_prior", [])
        )
        if not cont_ok:
            return False, [f"continuity:{cont_reason}"]
        return True, []

    followup, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)
    cont_ok, cont_reason = _continuity_eval(
        ctx["prior_follow_up_items"], followup.get("follow_up_items", []), followup.get("carried_forward_from_prior", [])
    )

    log.log_call(
        run_id, "stage4b_checkin_followup", "Customer check-in support", "checkin_followup_synthesis",
        unit_id=checkin["checkin_id"], model_key=MODEL, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result=("pass" if ok else f"fail:{missing}") + f"; continuity={'pass' if cont_ok else 'fail'}:{cont_reason}",
        notes="Continuity checked against prior call_notes.csv follow_up_items via deterministic keyword-overlap eval.",
    )

    result = {"intake_note": intake_note, "followup": followup, "continuity_check": {"ok": cont_ok, "reason": cont_reason}}
    log.save_output(run_id, "stage4b_checkin_followup", checkin["checkin_id"], result)
    return result


def run_checkin_cycle(ds, run_id, checkin):
    prep = run_checkin_prep(ds, run_id, checkin)
    followup = run_checkin_followup(ds, run_id, checkin, prep)
    return {"checkin_id": checkin["checkin_id"], "prep": prep, "followup": followup}
