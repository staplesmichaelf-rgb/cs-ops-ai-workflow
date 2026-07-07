"""
Premium capability: weekly full-history strategic account deep-dive.

Everything in stages 1-8 is a "lean" design: short, structured, current-state
context (this week's health score, this week's open tickets, the single
most recent call note). That is what keeps annual cost near ~$240/year (see
logs/token_usage_log.csv and token_math/Token_Math_Workbook.xlsx "Lean
Operating Tier").

This stage models the opposite end of the spectrum: a genuinely deep,
full-history strategic review per account -- the kind of prep a CSM would
want before a QBR or renewal negotiation -- built by ingesting the ENTIRE
historical record for the account (every usage snapshot, every ticket ever
filed, every call note ever taken), not just this week's slice. That is a
large-context, high-value, and genuinely expensive capability, which is
exactly the kind of workload needed to meaningfully use a $50k/year budget
at 750 accounts (see Candidate Assumptions, "Why the lean design alone only
uses $242/year").

The provided dataset only has ~3 weeks of usage history and 1-2 tickets/
call-notes per account (by design -- it's a small demo dataset). To size
this component's real token cost, this module synthesizes an illustrative
~2-year history per account (104 weekly usage snapshots, ~40 tickets, ~24
monthly call notes) by extrapolating the real account's trend direction with
deterministic variation -- clearly a synthetic augmentation for TOKEN-SIZING
purposes only, permitted by the assignment's "may create additional mock
examples if needed." The actual strategic-review OUTPUT for the real 18-
account sample in stages 1-8 is unaffected; this is a separate, opt-in
premium stage.
"""

import hashlib
import json

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log

MODEL = "claude-opus-4.7"

SYSTEM = """You are a senior customer success strategist producing a comprehensive, QBR-ready
strategic account review. You are given the ENTIRE historical record for one account: every
usage snapshot, every support ticket ever filed, and every call note ever taken, spanning
approximately two years, plus current account fields.
Synthesize this into a strategic brief covering: the full trajectory (not just recent weeks),
recurring themes across tickets/calls, inflection points where health or usage shifted and why,
expansion readiness, renewal risk/strategy, relationship health, and a concrete 90-day playbook.
Respond with ONLY JSON:
{"account_id":..., "two_year_trajectory_summary":..., "recurring_themes": [...],
 "key_inflection_points": [...], "expansion_readiness": {"score": 0-100, "rationale":...},
 "renewal_strategy":..., "relationship_health":..., "recommended_90_day_playbook": [...],
 "confidence": 0-1}"""


def _seeded_value(key, low, high):
    h = int(hashlib.sha256(key.encode()).hexdigest(), 16)
    return low + (h % 10_000) / 10_000 * (high - low)


def _synthesize_two_year_history(ds, account_id):
    acct = ds.accounts[account_id]
    real_usage = ds.usage_by_account.get(account_id, [])
    real_tickets = ds.tickets_by_account.get(account_id, [])
    real_notes = ds.notes_by_account.get(account_id, [])
    trend = acct["product_usage_trend"]
    base_users = int(real_usage[0]["active_users"]) if real_usage else 50

    usage_history = []
    users = base_users
    for week in range(104, 0, -1):
        drift = _seeded_value(f"{account_id}-usage-{week}", -0.03, 0.02 if trend == "growing" else -0.01)
        users = max(1, int(users * (1 + drift)))
        usage_history.append({
            "week_offset": -week, "active_users": users,
            "usage_trend_at_time": "growing" if drift > 0 else ("flat" if abs(drift) < 0.005 else "declining"),
        })
    usage_history.extend([
        {"week_offset": 0, "active_users": int(r["active_users"]), "usage_trend_at_time": r["usage_trend"]}
        for r in real_usage
    ])

    ticket_themes = [
        ("integration/sync reliability", "Customer reported repeated failures syncing data between our platform and their downstream systems; frontline confirmed logs showed intermittent timeout errors during peak load windows, requiring a follow-up engineering ticket to isolate root cause."),
        ("reporting/export accuracy", "Admin flagged that scheduled report exports were missing recent transactions; investigation traced the gap to a caching layer refresh delay, resolved with a manual cache flush and a recommendation to shorten the refresh interval."),
        ("onboarding friction", "New team members struggled to complete the guided setup flow; support walked them through the missing permission grants and provided a supplemental onboarding checklist tailored to their department structure."),
        ("permissions/admin confusion", "Admin team could not determine why certain users lacked access to a shared workspace; root cause was an inherited permission override from a deprecated user group that had not been cleaned up during a prior reorg."),
        ("mobile adoption", "Field team reported the mobile app logged them out unexpectedly during shift changes; this was traced to a session-timeout setting mismatched with their shift length, and was resolved by adjusting the account-level session policy."),
        ("premium feature inquiry", "Product operations lead asked for a walkthrough of the premium automation module ahead of a planned expansion; a working session was scheduled and a tailored ROI estimate was provided based on their current usage patterns."),
        ("executive escalation", "An executive sponsor raised concerns after a service disruption affected a customer-facing workflow; a dedicated incident summary and remediation timeline was shared directly with the sponsor within 24 hours."),
        ("renewal/usage review", "Ahead of the renewal window, the account team requested a consolidated usage-value summary; a report was compiled showing adoption trends, feature usage breadth, and comparative benchmarks against similar accounts."),
        ("champion transition", "The account's primary champion departed the company; a transition plan was put in place to re-establish the relationship with the incoming stakeholder, including a fresh onboarding refresh and expectation-setting call."),
    ]
    ticket_history = []
    for i in range(40):
        theme, narrative = ticket_themes[int(_seeded_value(f"{account_id}-ticket-theme-{i}", 0, len(ticket_themes)))]
        severity = ["Low", "Medium", "High"][int(_seeded_value(f"{account_id}-ticket-sev-{i}", 0, 3))]
        ticket_history.append({
            "month_offset": round(-24 + i * 0.6, 1), "theme": theme, "severity": severity,
            "summary": narrative,
            "resolution_notes": f"Resolved via standard {theme.split('/')[0]} playbook; customer sentiment at close was "
                                f"{'positive' if _seeded_value(f'{account_id}-sentiment-{i}', 0, 1) > 0.35 else 'neutral'}.",
        })
    ticket_history.extend([
        {"month_offset": 0, "theme": "current", "severity": t["severity"], "summary": t["issue_summary"],
         "resolution_notes": t["frontline_notes"]}
        for t in real_tickets
    ])

    call_note_history = []
    call_topics = [
        "quarterly business review covering adoption trends, open risks, and roadmap alignment",
        "technical deep-dive on integration architecture and upcoming API migration plans",
        "executive relationship check-in focused on strategic priorities for the coming year",
        "renewal planning session reviewing contract terms, usage growth, and budget cycle timing",
        "training and enablement session for a newly onboarded team within the account",
        "escalation follow-up confirming resolution of a previously reported incident",
    ]
    for i in range(24):
        topic = call_topics[int(_seeded_value(f"{account_id}-topic-{i}", 0, len(call_topics)))]
        positive = _seeded_value(f"{account_id}-call-{i}", 0, 1) > 0.4
        call_note_history.append({
            "month_offset": -24 + i,
            "summary": (
                f"Monthly check-in call: {topic}. Attendees discussed current account health, reviewed progress "
                f"against prior action items, and confirmed next steps. Overall tone of the conversation was "
                f"{'constructive and forward-looking' if positive else 'mixed, with some unresolved concerns raised'}."
            ),
            "risk_or_blocker": (
                "None material; account trajectory considered stable at time of call."
                if _seeded_value(f"{account_id}-risk-{i}", 0, 1) > 0.3
                else "Minor friction noted around adoption pace in one department; owner assigned to follow up within two weeks."
            ),
            "follow_up_committed": (
                "Send updated onboarding materials to the newly added team members."
                if i % 3 == 0 else "Share a usage benchmark comparison ahead of the next check-in."
            ),
        })
    call_note_history.extend([
        {"month_offset": 0, "summary": n["summary"], "risk_or_blocker": n["risk_or_blocker"],
         "follow_up_committed": n["follow_up_items"]}
        for n in real_notes
    ])

    return {
        "account": acct,
        "usage_history_2yr_weekly": usage_history,
        "ticket_history_2yr": ticket_history,
        "call_note_history_2yr_monthly": call_note_history,
    }


def _synth_deep_dive(full_history, account_id):
    acct = full_history["account"]
    themes = {}
    for t in full_history["ticket_history_2yr"]:
        themes[t["theme"]] = themes.get(t["theme"], 0) + 1
    top_themes = sorted(themes.items(), key=lambda x: -x[1])[:3]
    return json.dumps({
        "account_id": account_id,
        "two_year_trajectory_summary": (
            f"Over the trailing ~2 years, {acct['account_name']} usage trend has been {acct['product_usage_trend']}, "
            f"currently at health score {acct['current_health_score']} (was {acct['previous_health_score']}). "
            f"{len(full_history['ticket_history_2yr'])} tickets and {len(full_history['call_note_history_2yr_monthly'])} "
            f"check-in calls on record."
        ),
        "recurring_themes": [f"{name} ({count} tickets over 2 years)" for name, count in top_themes],
        "key_inflection_points": [
            f"Most recent quarter: health moved from {acct['previous_health_score']} to {acct['current_health_score']}.",
        ],
        "expansion_readiness": {
            "score": 70 if acct["expansion_signal"] == "high" else (40 if acct["expansion_signal"] == "medium" else 15),
            "rationale": f"Expansion signal on file: {acct['expansion_signal']}; NPS {acct['nps_score']}.",
        },
        "renewal_strategy": f"Renewal {acct['renewal_date']}: lead with {top_themes[0][0] if top_themes else 'usage value'} resolution proof points.",
        "relationship_health": "Stable" if int(acct["nps_score"]) >= 7 else "At risk -- needs executive-level relationship investment.",
        "recommended_90_day_playbook": [
            "Week 1-2: Executive relationship check-in referencing full account history, not just this quarter.",
            "Week 3-6: Address top recurring theme with a dedicated remediation or enablement plan.",
            "Week 7-12: Revisit expansion/renewal conversation with a 2-year value narrative.",
        ],
        "confidence": 0.8,
    })


def run_deep_dive(ds, run_id, account_id):
    full_history = _synthesize_two_year_history(ds, account_id)
    prompt = (
        "Produce the comprehensive strategic account review from this full historical record.\n\n"
        + json.dumps(full_history, indent=2, default=str)
    )

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: include all required JSON keys."
        text, in_tok, out_tok, source = llm.complete(
            "claude-opus-4-7", SYSTEM, p, lambda: _synth_deep_dive(full_history, account_id), max_tokens=1200
        )
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(
            parsed, ["account_id", "two_year_trajectory_summary", "expansion_readiness", "renewal_strategy", "recommended_90_day_playbook"]
        )

    result, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage9_deep_dive", "Account monitoring (premium)", "weekly_full_context_deep_dive",
        unit_id=account_id, model_key=MODEL, input_tokens=meta["input_tokens"], output_tokens=meta["output_tokens"],
        source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes="Weekly, full ~2-year history (synthetic augmentation of the real account's trend for token-sizing; "
              "see stage9_deep_dive.py docstring). Illustrates the premium high-context capability, distinct from "
              "the lean current-state design in stages 1-8.",
    )
    log.save_output(run_id, "stage9_deep_dive", account_id, result)
    return result
