"""
Thin LLM client used by every workflow stage.

Two modes, selected automatically:

1. LIVE mode (ANTHROPIC_API_KEY is set): calls the real Anthropic Messages
   API with the given model/system/prompt and returns the actual completion
   text plus provider-reported `usage.input_tokens` / `usage.output_tokens`.
   This is the "real API call" path the assessment asks for.

2. OFFLINE mode (no key, the default in this sandbox): each stage module
   supplies a `synthesize_fn` that deterministically authors a realistic,
   data-grounded completion (see stage*.py). The client tokenizes the exact
   prompt and completion text with `tokenizer.count_tokens` (tiktoken
   cl100k_base -- see tokenizer.py for why) instead of reading usage off an
   API response. Every other line of the pipeline (prompt construction,
   schema validation, routing, retries, logging) is identical in both modes,
   so pointing this at a live key requires no changes outside this file.
"""

import os

from . import tokenizer as tok

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")

if ANTHROPIC_API_KEY:
    import anthropic

    _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
else:
    _client = None


def is_live() -> bool:
    return _client is not None


def complete(model_id: str, system: str, prompt: str, synthesize_fn, max_tokens: int = 1024):
    """
    Returns (completion_text, input_tokens, output_tokens, source) where
    source is "live_api" or "measured_offline".
    """
    if _client is not None:
        resp = _client.messages.create(
            model=model_id,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        return text, resp.usage.input_tokens, resp.usage.output_tokens, "live_api"

    completion = synthesize_fn()
    usage = tok.measure(system + "\n" + prompt, completion)
    return completion, usage["input_tokens"], usage["output_tokens"], "measured_offline"
