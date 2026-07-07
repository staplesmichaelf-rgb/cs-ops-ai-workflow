"""
Pricing reference, cadence factors, and model routing config.

Prices are copied verbatim from the "Pricing Reference" tab of the shared
Token Math Workbook (Anthropic block only, per candidate scope decision to
route generation/reasoning exclusively through Anthropic models). Effective
date and source URL are preserved for audit.

Effective date: 2026-05-17
Source: https://platform.claude.com/docs/en/about-claude/pricing
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    provider: str
    model: str
    api_model_id: str
    input_per_1m: float
    output_per_1m: float
    cached_input_per_1m: float
    use_case: str


PRICING = {
    "claude-opus-4.7": ModelPrice(
        provider="Anthropic",
        model="Claude Opus 4.7",
        api_model_id="claude-opus-4-7",
        input_per_1m=5.000,
        output_per_1m=25.000,
        cached_input_per_1m=0.500,
        use_case="Frontier reasoning, complex escalation, deep analysis, advanced agents",
    ),
    "claude-sonnet-4.6": ModelPrice(
        provider="Anthropic",
        model="Claude Sonnet 4.6",
        api_model_id="claude-sonnet-4-6",
        input_per_1m=3.000,
        output_per_1m=15.000,
        cached_input_per_1m=0.300,
        use_case="High-quality general reasoning/drafting, complex customer workflows, evaluation",
    ),
    "claude-haiku-4.5": ModelPrice(
        provider="Anthropic",
        model="Claude Haiku 4.5",
        api_model_id="claude-haiku-4-5",
        input_per_1m=1.000,
        output_per_1m=5.000,
        cached_input_per_1m=0.100,
        use_case="Fast/high-volume triage, classification, extraction, lightweight routing",
    ),
    # Embeddings have no Anthropic equivalent on the pricing sheet. Used only
    # for the memory/retrieval component (indexing call notes / tickets for
    # semantic recall) -- not for generation or reasoning. See
    # Candidate Assumptions, item on memory/retrieval model choice.
    "text-embedding-3-small": ModelPrice(
        provider="OpenAI",
        model="text-embedding-3-small",
        api_model_id="text-embedding-3-small",
        input_per_1m=0.020,
        output_per_1m=0.000,
        cached_input_per_1m=0.000,
        use_case="Low-cost semantic search, memory/retrieval indexing, RAG embeddings",
    ),
}

CADENCE_FACTORS = {
    "business_day": 260,
    "calendar_day": 365,
    "weekly": 52,
    "biweekly": 26,
    "monthly": 12,
    "quarterly": 4,
    "annual": 1,
}


def cost_for_tokens(model_key: str, input_tokens: int, output_tokens: int) -> float:
    p = PRICING[model_key]
    return (input_tokens / 1_000_000) * p.input_per_1m + (
        output_tokens / 1_000_000
    ) * p.output_per_1m
