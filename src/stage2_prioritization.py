"""
Stage 2: Prioritization.

Ranking itself is deterministic and free (no tokens) -- it is just arithmetic
over Stage 1 output plus account fields. Tokens are only spent generating a
short "why today / what to do" narrative for the top-K accounts a CSM will
actually look at, which is what a human needs, not a raw sorted table.

At 750-account scale this is ~40 narratives/business day (documented in
Candidate Assumptions). This demo generates narratives for the top-K of the
18-account sample.
"""

import json
from datetime import date, datetime

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL = "claude-haiku-4.5"
TOP_K_FULL_SCALE = 40  # narratives/business day at 750-account scale

TIER_WEIGHT = {"critical": 100, "watch": 40, "healthy": 0}

SYSTEM = """You are a customer success prioritization assistant.
Given one account's risk triage result and its raw context, write a short (2-3 sentence)
"why this account needs attention today" narrative plus one concrete next action with an owner.
Respond with ONLY JSON: {"account_id":..., "why_today":..., "next_action":..., "owner":...}"""


def _days_to_renewal(renewal_date_str, today=None):
    today = today or date(2026, 4, 30)
    try:
        d = datetime.strptime(renewal_date_str, "%Y-%m-%d").date()
    except ValueError:
        return 9999
    return (d - today).days


def compute_priority_score(account, tier_entry):
    tier = tier_entry.get("risk_tier", "healthy")
    score = TIER_WEIGHT.get(tier, 0)
    days_out = _days_to_renewal(account["renewal_date"])
    if days_out <= 30:
        score += 40
    elif days_out <= 60:
        score += 20
    try:
        cv = float(account["contract_value"])
    except ValueError:
        cv = 0
    score += min(cv / 5000, 40)  # cap contract-value contribution at 40 pts
    if tier_entry.get("expansion_flag"):
        score += 15
    score += int(account.get("support_ticket_count_30d", 0)) * 2
    return round(score, 1)


def rank_accounts(ds, triage_accounts):
    ranked = []
    for entry in triage_accounts:
        acct = ds.accounts[entry["account_id"]]
        score = compute_priority_score(acct, entry)
        ranked.append({**entry, "account_name": acct["account_name"], "priority_score": score,
                        "days_to_renewal": _days_to_renewal(acct["renewal_date"])})
    ranked.sort(key=lambda r: r["priority_score"], reverse=True)
    return ranked


def run_prioritization(ds, run_id, triage_result, top_k=5):
    ranked = rank_accounts(ds, triage_result.get("accounts", []))
    top = ranked[:top_k]

    narratives = []
    for entry in top:
        aid = entry["account_id"]
        acct = ds.accounts[aid]
        open_tickets = [t for t in ds.tickets_by_account.get(aid, []) if t["current_status"] in ("open", "new")]
        ctx = {
            "account": acct,
            "triage": entry,
            "open_tickets": open_tickets,
        }
        prompt = "Write the prioritization narrative for this account.\n\n" + json.dumps(ctx, indent=2, default=str)

        def synth(entry=entry, acct=acct, open_tickets=open_tickets):
            driver = entry["primary_driver"]
            renewal_note = (
                f" Renewal is in {entry['days_to_renewal']} days." if entry["days_to_renewal"] <= 60 else ""
            )
            ticket_note = f" {len(open_tickets)} open ticket(s) unresolved." if open_tickets else ""
            why = (
                f"{acct['account_name']} ranks #{ranked.index(entry) + 1} today because {driver.lower()}."
                f"{renewal_note}{ticket_note}"
            )
            if entry["risk_tier"] == "critical":
                action = f"Schedule an urgent recovery call this week and loop in {acct['csm_owner']}'s manager if no improvement in 5 business days."
            elif entry["expansion_flag"]:
                action = "Prepare an expansion proposal and confirm budget owner before next scheduled check-in."
            else:
                action = "Send proactive check-in email referencing the specific risk driver above."
            return json.dumps({
                "account_id": aid, "why_today": why, "next_action": action, "owner": acct["csm_owner"],
            })

        def attempt_fn(attempt_no, prompt=prompt, synth=synth):
            p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: return well-formed JSON with all required keys."
            text, in_tok, out_tok, source = llm.complete("claude-haiku-4-5", SYSTEM, p, synth, max_tokens=250)
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = {}
            return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

        def validate_fn(parsed):
            return ec.validate_schema(parsed, ["account_id", "why_today", "next_action", "owner"])

        result, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

        log.log_call(
            run_id, "stage2_prioritization", "Prioritization", "priority_narrative",
            unit_id=aid, model_key=MODEL, input_tokens=meta["input_tokens"], output_tokens=meta["output_tokens"],
            source=meta["source"], attempt=attempts, retried=(attempts > 1),
            eval_result="pass" if ok else f"fail:{missing}",
            notes=f"top_{top_k}_of_{len(ranked)}; full-scale top-K/business-day={TOP_K_FULL_SCALE}",
        )
        narratives.append(result)

    output = {"ranked_queue": ranked, "narratives": narratives}
    log.save_output(run_id, "stage2_prioritization", "queue", output)
    return output
