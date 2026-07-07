"""
Stage 5: Output quality review.

Two components:

  5a. quality_review_firstpass - Haiku 4.5, EVERY customer-facing/account-
      management output produced that week. Scores the draft against each
      quality_standard_id actually requested for that output (from
      junior_outputs.csv's quality_standard_ids column) and proposes a
      route: auto_approve / route_for_correction / escalate_rewrite.
      A rubric-coverage eval (`ec.qa_rubric_check`) rejects any review that
      doesn't score every requested standard -- this is the retry driver.

  5b. quality_review_correction - Sonnet 4.6, only for drafts whose route
      (after a guardrail) is route_for_correction or escalate_rewrite.
      Produces a corrected draft plus a explicit list of what changed and
      which standard(s) it fixes.

Guardrail: a failing score on QS003 (Risk accuracy) or QS005 (Escalation
judgment) forces at least route_for_correction regardless of the first-pass
overall verdict -- risk/escalation misses are not allowed to slip through on
a borderline "looks fine" verdict.
"""

import json

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL_5A = "claude-haiku-4.5"
MODEL_5B = "claude-sonnet-4.6"

FULL_SCALE_WEEKLY_OUTPUT_VOLUME = 150  # assumed weekly draft volume across 750 accounts
ESCALATED_SHARE_ASSUMPTION = 0.18       # share routed to Sonnet correction, per Candidate Assumptions

SYSTEM_5A = """You are a CS quality reviewer. You score ONE draft output against a set of quality
standards (each with an id and description). For EACH requested standard_id, give "pass" or "fail"
plus a one-sentence reason. Then give an overall_verdict: "approve" | "minor_revision" | "major_revision"
and a route: "auto_approve" | "route_for_correction" | "escalate_rewrite".
Respond with ONLY JSON:
{"output_id":..., "standard_scores": {"QS00X": {"result":"pass|fail","reason":...}, ...},
 "overall_verdict":..., "route":...}"""

SYSTEM_5B = """You are a senior CS editor. You are given a draft output that failed quality review,
the specific standards it failed, and account context. Rewrite the draft to fix the failures while
preserving anything that was already correct. Keep it concise and customer-appropriate.
Respond with ONLY JSON:
{"output_id":..., "corrected_draft":..., "changes_made": [...], "standards_fixed": [...]}"""


def _synth_firstpass(output_row, standards, acct):
    ids = [s.strip() for s in output_row["quality_standard_ids"].split(";") if s.strip()]
    text = output_row["draft_text"].lower()
    scores = {}
    for sid in ids:
        std = standards.get(sid, {})
        name = std.get("standard_name", sid)
        if sid == "QS001":  # customer-specific context
            generic_hedge = any(k in text for k in ("checking", "will update you soon", "sometime"))
            scores[sid] = (
                {"result": "fail", "reason": f"Draft is generic and does not reference {acct.get('account_name','the account')}'s specific situation ({acct.get('notes','')})."}
                if generic_hedge
                else {"result": "pass", "reason": "References account-specific situation."}
            )
        elif sid == "QS002":  # actionability
            has_concrete = any(k in text for k in ("by ", "within", "phase", "day", "plan", "steps"))
            scores[sid] = {"result": "pass", "reason": "Gives concrete steps/timing."} if has_concrete else {"result": "fail", "reason": "No concrete next step, owner, or timing given."}
        elif sid == "QS003":  # risk accuracy
            overstates = "probably going to churn" in text or "immediately" in text
            if overstates:
                scores[sid] = {"result": "fail", "reason": "Overstates risk with alarmist language not supported by a confirmed churn signal."}
            elif "we are checking" in text or "will update you soon" in text:
                scores[sid] = {"result": "fail", "reason": "Understates a confirmed severe blocker (SSO failure) with vague reassurance."}
            else:
                scores[sid] = {"result": "pass", "reason": "Risk framing appears proportionate to account context."}
        elif sid == "QS004":  # tone/clarity
            scores[sid] = {"result": "pass", "reason": "Concise and professional."}
        elif sid == "QS005":  # escalation judgment
            needs_escalation = acct.get("current_health_score") and int(acct["current_health_score"]) < 55
            mentions_escalation = any(k in text for k in ("escalat", "manager", "specialist"))
            if needs_escalation and not mentions_escalation:
                scores[sid] = {"result": "fail", "reason": "Account is high-risk but draft does not escalate or set executive expectations."}
            else:
                scores[sid] = {"result": "pass", "reason": "Escalation posture matches account risk level."}
        elif sid == "QS006":  # follow-up continuity
            scores[sid] = {"result": "fail", "reason": "Does not reference or carry forward any prior open commitment."} if "?" in text and len(text) < 90 else {"result": "pass", "reason": "Carries forward relevant prior context."}
        else:
            scores[sid] = {"result": "pass", "reason": "No specific concern identified."}

    fails = [sid for sid, s in scores.items() if s["result"] == "fail"]
    if not fails:
        verdict, route = "approve", "auto_approve"
    elif len(fails) == 1:
        verdict, route = "minor_revision", "route_for_correction"
    else:
        verdict, route = "major_revision", "escalate_rewrite"

    return json.dumps({
        "output_id": output_row["output_id"], "standard_scores": scores,
        "overall_verdict": verdict, "route": route,
    })


def _synth_correction(output_row, review, acct):
    fails = [sid for sid, s in review["standard_scores"].items() if s["result"] == "fail"]
    draft = output_row["draft_text"]
    corrected = draft
    changes = []
    if "QS003" in fails:
        corrected = corrected.replace(
            "We are checking the SSO issue and will update you soon.",
            "Engineering has identified the recurring SSO error affecting your admin users and is deploying a fix; "
            "we will confirm resolution with your team by end of day tomorrow.",
        )
        changes.append("Replaced vague reassurance with an accurate, specific risk/status statement (QS003).")
    if "QS002" in fails:
        if "renewal makes sense" in corrected:
            corrected = corrected.replace(
                "Your team has used the product a lot this year and we think renewal makes sense.",
                "Your team's usage grew across active users and key features this year; we recommend renewing by "
                f"{acct.get('renewal_date','the renewal date')}, and we've attached a usage-value summary to support the conversation.",
            )
        changes.append("Added concrete usage evidence, a date, and a next step (QS002).")
    if "QS005" in fails:
        corrected += " Given the severity of this issue, we've escalated internally and a manager will confirm the resolution timeline directly with your team."
        changes.append("Added explicit escalation statement matching the account's risk level (QS005).")
    if "QS001" in fails and corrected == draft:
        corrected = f"Regarding {acct.get('account_name','your account')}'s current situation ({acct.get('notes','')}): " + corrected
        changes.append("Anchored the draft to the account's specific, on-file situation (QS001).")
    if not changes:
        changes.append("No structural change needed beyond tone tightening.")
    return json.dumps({
        "output_id": output_row["output_id"], "corrected_draft": corrected,
        "changes_made": changes, "standards_fixed": fails,
    })


def review_output(ds, run_id, output_row):
    acct = ds.accounts.get(output_row["account_id"], {})
    ids = [s.strip() for s in output_row["quality_standard_ids"].split(";") if s.strip()]
    standards_ctx = {sid: ds.quality_standards[sid] for sid in ids if sid in ds.quality_standards}

    prompt = "Review this draft output.\n\n" + json.dumps(
        {"output": output_row, "standards": standards_ctx, "account": acct}, indent=2, default=str
    )

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: score EVERY requested standard_id, no omissions."
        text, in_tok, out_tok, source = llm.complete(
            "claude-haiku-4-5", SYSTEM_5A, p, lambda: _synth_firstpass(output_row, ds.quality_standards, acct), max_tokens=500
        )
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        ok, missing = ec.validate_schema(parsed, ["output_id", "standard_scores", "overall_verdict", "route"])
        if not ok:
            return ok, missing
        return ec.qa_rubric_check(parsed, ids)

    review, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    # Guardrail: QS003 / QS005 failure forces at least route_for_correction.
    scores = review.get("standard_scores", {})
    risk_fail = scores.get("QS003", {}).get("result") == "fail" or scores.get("QS005", {}).get("result") == "fail"
    route = review.get("route", "auto_approve")
    guardrail_overridden = False
    if risk_fail and route == "auto_approve":
        route = "route_for_correction"
        guardrail_overridden = True
    review["route"] = route

    log.log_call(
        run_id, "stage5a_quality_firstpass", "Output quality review", "quality_review_firstpass",
        unit_id=output_row["output_id"], model_key=MODEL_5A, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes=f"rubric_ids={ids}; guardrail_overridden={guardrail_overridden}",
    )

    correction = None
    if route in ("route_for_correction", "escalate_rewrite"):
        prompt_b = "Correct this draft.\n\n" + json.dumps(
            {"output": output_row, "review": review, "account": acct}, indent=2, default=str
        )

        def attempt_fn_b(attempt_no):
            p = prompt_b if attempt_no == 1 else prompt_b + "\n\nREMINDER: return well-formed JSON with all required keys."
            text, in_tok, out_tok, source = llm.complete(
                "claude-sonnet-4-6", SYSTEM_5B, p, lambda: _synth_correction(output_row, review, acct), max_tokens=500
            )
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = {}
            return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

        def validate_fn_b(parsed):
            return ec.validate_schema(parsed, ["output_id", "corrected_draft", "changes_made"])

        correction, meta_b, attempts_b, ok_b, missing_b = ec.with_retry(attempt_fn_b, validate_fn_b, max_attempts=2)

        log.log_call(
            run_id, "stage5b_quality_correction", "Output quality review", "quality_review_correction",
            unit_id=output_row["output_id"], model_key=MODEL_5B, input_tokens=meta_b["input_tokens"],
            output_tokens=meta_b["output_tokens"], source=meta_b["source"], attempt=attempts_b, retried=(attempts_b > 1),
            eval_result="pass" if ok_b else f"fail:{missing_b}",
            notes=f"route={route}",
        )

    result = {"output_id": output_row["output_id"], "review": review, "guardrail_overridden": guardrail_overridden, "correction": correction}
    log.save_output(run_id, "stage5_quality_review", output_row["output_id"], result)
    return result


def run_quality_review(ds, run_id, outputs=None):
    outputs = outputs if outputs is not None else ds.junior_outputs
    return [review_output(ds, run_id, o) for o in outputs]
