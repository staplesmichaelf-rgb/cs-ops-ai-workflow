"""Per-call token/cost logging shared by every workflow stage."""

import csv
import json
import os
import time

from . import pricing as pr

LOG_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs")
TOKEN_LOG_PATH = os.path.join(LOG_DIR, "token_usage_log.csv")

_FIELDS = [
    "timestamp", "run_id", "stage", "operating_area", "component", "unit_id",
    "model_key", "model_name", "source", "attempt", "retried",
    "input_tokens", "output_tokens", "cost_usd", "eval_result", "notes",
]


def _ensure_log():
    os.makedirs(LOG_DIR, exist_ok=True)
    if not os.path.exists(TOKEN_LOG_PATH):
        with open(TOKEN_LOG_PATH, "w", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=_FIELDS).writeheader()


def log_call(
    run_id, stage, operating_area, component, unit_id, model_key,
    input_tokens, output_tokens, source, attempt=1, retried=False,
    eval_result="", notes="",
):
    _ensure_log()
    cost = pr.cost_for_tokens(model_key, input_tokens, output_tokens)
    row = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "run_id": run_id,
        "stage": stage,
        "operating_area": operating_area,
        "component": component,
        "unit_id": unit_id,
        "model_key": model_key,
        "model_name": pr.PRICING[model_key].model,
        "source": source,
        "attempt": attempt,
        "retried": retried,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": round(cost, 8),
        "eval_result": eval_result,
        "notes": notes,
    }
    with open(TOKEN_LOG_PATH, "a", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=_FIELDS).writerow(row)
    return cost


def reset_log():
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(TOKEN_LOG_PATH, "w", newline="", encoding="utf-8") as f:
        csv.DictWriter(f, fieldnames=_FIELDS).writeheader()


def save_output(run_id, stage, unit_id, payload: dict):
    out_dir = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "outputs", run_id
    )
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{stage}__{unit_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, default=str)
    return path
