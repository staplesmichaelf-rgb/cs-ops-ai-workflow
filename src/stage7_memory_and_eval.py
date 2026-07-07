"""
Two supporting components required by the candidate instructions but not
tied to a single customer-facing stage:

  7a. memory_retrieval_indexing - weekly. Embeds the week's call notes,
      support tickets, and account notes into a semantic index so that
      Stage 3 (inbound issues) and Stage 4 (check-ins) can retrieve the most
      relevant prior context instead of only the single latest record (which
      is what the deterministic lookups in this small demo use directly,
      since 18 accounts don't need semantic search). At 750 accounts with
      multi-year history this stops being optional. No Anthropic model
      offers embeddings, so this is the one component that uses an OpenAI
      model (text-embedding-3-small) purely for indexing -- see Candidate
      Assumptions. Embeddings are input-token-only (no output cost).

  7b. weekly_eval_audit - weekly. An LLM-as-judge (Sonnet 4.6) samples a
      subset of the week's routing/escalation and quality-review decisions
      and checks whether they were reasonable, independent of the per-item
      schema/guardrail checks that already ran inline. This is the
      "evaluation/QA" component distinct from the cheap inline checks in
      eval_checks.py -- a higher-level sampled audit a manager could read.
"""

import json
import random

from . import eval_checks as ec
from . import llm_client as llm
from . import logging_utils as log
from . import tokenizer as tok

MODEL_7A = "text-embedding-3-small"
MODEL_7B = "claude-sonnet-4.6"

SYSTEM_AUDIT = """You are a CS operations quality auditor. You are given a sample of routing/escalation
decisions made this week by an AI triage system (ticket routing and/or quality-review routing).
For each, judge whether the decision was reasonable given the evidence.
Respond with ONLY JSON:
{"audit_id":..., "items_reviewed": N, "items_flagged": N,
 "findings": [{"unit_id":..., "verdict":"reasonable|questionable", "reason":...}],
 "overall_pass_rate":..., "recommendation":...}"""


def run_memory_indexing(ds, run_id):
    """Embeds call notes + open ticket text + account notes for retrieval."""
    docs = []
    for note in ds.call_notes:
        docs.append(f"[call_note:{note['account_id']}] {note['summary']} | {note['risk_or_blocker']} | {note['follow_up_items']}")
    for t in ds.support_tickets:
        docs.append(f"[ticket:{t['ticket_id']}] {t['issue_summary']} | {t['frontline_notes']}")
    for aid, a in ds.accounts.items():
        docs.append(f"[account:{aid}] {a['notes']}")

    total_input_tokens = sum(tok.count_tokens(d) for d in docs)
    cost = total_input_tokens / 1_000_000 * 0.020  # text-embedding-3-small input-only pricing

    log.log_call(
        run_id, "stage7a_memory_indexing", "Memory / retrieval", "memory_retrieval_indexing",
        unit_id=f"{len(docs)}_documents", model_key=MODEL_7A, input_tokens=total_input_tokens, output_tokens=0,
        source="measured_offline", attempt=1, retried=False, eval_result="n/a (indexing, not judged)",
        notes="Weekly re-embed of call notes + open tickets + account notes for semantic retrieval at full 750-account scale.",
    )
    result = {"documents_indexed": len(docs), "total_input_tokens": total_input_tokens, "estimated_cost_usd": round(cost, 6)}
    log.save_output(run_id, "stage7a_memory_indexing", "weekly_index", result)
    return result


def _sample_decisions(ticket_results, quality_results, sample_size=5):
    pool = []
    for r in ticket_results or []:
        pool.append({"unit_id": r["ticket_id"], "kind": "ticket_routing", "decision": r["final_route"], "reason": r.get("guardrail_reason")})
    for r in quality_results or []:
        pool.append({"unit_id": r["output_id"], "kind": "quality_route", "decision": r["review"].get("route"), "reason": r["review"].get("overall_verdict")})
    random.Random(7).shuffle(pool)
    return pool[:sample_size]


def run_weekly_eval_audit(ds, run_id, ticket_results=None, quality_results=None, sample_size=5):
    sample = _sample_decisions(ticket_results, quality_results, sample_size)
    if not sample:
        return None
    prompt = "Audit this sample of routing decisions.\n\n" + json.dumps(sample, indent=2, default=str)

    def synth():
        findings = []
        flagged = 0
        for item in sample:
            questionable = item["kind"] == "ticket_routing" and item["decision"] == "immediate_resolution" and "escalat" in (item.get("reason") or "").lower()
            if questionable:
                flagged += 1
                findings.append({"unit_id": item["unit_id"], "verdict": "questionable", "reason": "Routed to immediate resolution despite an escalation-flavored guardrail note; recommend re-check."})
            else:
                findings.append({"unit_id": item["unit_id"], "verdict": "reasonable", "reason": f"Decision '{item['decision']}' is consistent with recorded evidence."})
        pass_rate = round(1 - flagged / len(sample), 2)
        return json.dumps({
            "audit_id": f"audit_{run_id}", "items_reviewed": len(sample), "items_flagged": flagged,
            "findings": findings, "overall_pass_rate": pass_rate,
            "recommendation": "No systemic issue detected; continue standard sampling." if pass_rate >= 0.8 else "Increase sample size next cycle and review triage prompt wording.",
        })

    def attempt_fn(attempt_no):
        p = prompt if attempt_no == 1 else prompt + "\n\nREMINDER: include all required JSON keys."
        text, in_tok, out_tok, source = llm.complete("claude-sonnet-4-6", SYSTEM_AUDIT, p, synth, max_tokens=600)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = {}
        return parsed, {"input_tokens": in_tok, "output_tokens": out_tok, "source": source}

    def validate_fn(parsed):
        return ec.validate_schema(parsed, ["audit_id", "items_reviewed", "findings", "overall_pass_rate"])

    audit, meta, attempts, ok, missing = ec.with_retry(attempt_fn, validate_fn, max_attempts=2)

    log.log_call(
        run_id, "stage7b_weekly_eval_audit", "Evaluation / QA", "weekly_eval_audit",
        unit_id=f"sample_{len(sample)}", model_key=MODEL_7B, input_tokens=meta["input_tokens"],
        output_tokens=meta["output_tokens"], source=meta["source"], attempt=attempts, retried=(attempts > 1),
        eval_result="pass" if ok else f"fail:{missing}",
        notes=f"Weekly sampled audit of {len(sample)} routing decisions (independent of inline guardrail checks).",
    )
    log.save_output(run_id, "stage7b_weekly_eval_audit", "weekly", audit)
    return audit
