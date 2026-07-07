"""
Evaluation / QA / reliability logic shared across stages.

Three kinds of checks are implemented, matching what the assessment asks for
("meaningful checks, eval logic, escalation paths, quality controls, and
failure handling"):

1. Schema validation + retry: every structured LLM output is checked for
   required keys before it is trusted. A missing/malformed field triggers one
   retry with a stricter reminder appended to the prompt. This is where the
   "retry / recheck rate" in the token math comes from -- it is not a made-up
   multiplier, it is driven by how often `validate_schema` actually fails
   against the synthesized/live outputs in this run.

2. Deterministic routing guardrails: the LLM's suggested route
   (immediate_resolution / scheduled_follow_up / escalation) is never trusted
   blindly. A small set of hard rules can force an upgrade to escalation
   (never a downgrade) regardless of what the model said. This is a cheap,
   auditable safety net that does not cost any tokens.

3. Rubric coverage check for quality review: an output review is only valid
   if it scores every quality_standard_id that was actually requested for
   that draft. Missing standards trigger a retry.
"""

RISK_KEYWORDS = (
    "sso", "security", "breach", "data loss", "outage", "legal",
    "executive", "exec sponsor", "champion left", "blocked",
)

HIGH_VALUE_THRESHOLD = 100_000


def validate_schema(obj: dict, required_keys) -> (bool, list):
    if not isinstance(obj, dict):
        return False, list(required_keys)
    missing = [k for k in required_keys if k not in obj or obj[k] in (None, "")]
    return (len(missing) == 0), missing


def apply_routing_guardrail(account: dict, ticket: dict, llm_route: str) -> dict:
    """
    Returns {"final_route": ..., "overridden": bool, "reason": str}
    Guardrail can only escalate the route, never soften it, and always wins.
    """
    order = {"immediate_resolution": 0, "scheduled_follow_up": 1, "escalation": 2}
    reasons = []

    forced = llm_route
    text_blob = " ".join([
        ticket.get("issue_summary", ""),
        ticket.get("frontline_notes", ""),
        account.get("notes", ""),
    ]).lower()

    if ticket.get("severity") == "High" and ticket.get("customer_sentiment") in (
        "frustrated", "negative", "concerned",
    ):
        reasons.append("High severity + negative/concerned sentiment")
        forced = "escalation" if order[forced] < order["escalation"] else forced

    try:
        contract_value = float(account.get("contract_value", 0))
    except ValueError:
        contract_value = 0
    if contract_value >= HIGH_VALUE_THRESHOLD and ticket.get("severity") == "High":
        reasons.append(f"High-value account (${contract_value:,.0f}) with High severity ticket")
        forced = "escalation" if order[forced] < order["escalation"] else forced

    if any(kw in text_blob for kw in RISK_KEYWORDS):
        hit = next(kw for kw in RISK_KEYWORDS if kw in text_blob)
        if order[forced] < order["scheduled_follow_up"]:
            reasons.append(f"Risk keyword match: '{hit}'")
            forced = "scheduled_follow_up"

    overridden = forced != llm_route
    return {
        "final_route": forced,
        "overridden": overridden,
        "reason": "; ".join(reasons) if reasons else "No guardrail triggered",
    }


def qa_rubric_check(review_obj: dict, required_standard_ids) -> (bool, list):
    scores = review_obj.get("standard_scores", {}) if isinstance(review_obj, dict) else {}
    missing = [sid for sid in required_standard_ids if sid not in scores]
    return (len(missing) == 0), missing


def with_retry(attempt_fn, validate_fn, max_attempts=2):
    """
    attempt_fn(attempt_number) -> (result, meta)
    validate_fn(result) -> (ok, missing)
    Returns (result, meta, attempts_used, final_ok, missing)
    """
    last = None
    for attempt in range(1, max_attempts + 1):
        result, meta = attempt_fn(attempt)
        ok, missing = validate_fn(result)
        last = (result, meta, attempt, ok, missing)
        if ok:
            return last
    return last
