"""Blind model judge: can DeepSeek pick generated customers out of a shuffled mix?

Each round shows the same number of real and generated customers, each with their orders,
under neutral labels in random order. The judge must name exactly half as generated. Accuracy
near 50% means the model cannot tell them apart; 100% means every generated record is
recognizable. The judge sees no field that only one side has, such as cohort markers.
"""

import json
import random

from pydantic import Field

from . import model_cli
from .spec import Model


class Verdict(Model):
    generated: list[str] = Field(description="Labels judged to be generated")
    clues: list[str] = Field(description="Short reasons, one per clue used")


PROMPT = """You are auditing a customer database for an online retailer.
Exactly {half} of the {total} customer records below are real and {half} were produced by a
data generator. Each record shows the customer and their orders.
Study names, emails, IDs, addresses, payment methods, baskets, prices, statuses and how the
fields relate. Name exactly {half} labels you believe are generated, and list the clues you
used. Return JSON {{"generated": [...], "clues": [...]}}.

{records}"""


def render(user, orders):
    return json.dumps({"customer": user, "orders": orders}, separators=(",", ":"))


def judge(real, generated, *, rounds, per_side, seed, log_dir=None, cache_dir=None):
    """Return per-round accuracy and the judge's clues. ``real``/``generated``: (user, orders)."""
    rng = random.Random(seed)
    results = []
    for round_index in range(rounds):
        sample = [(r, False) for r in rng.sample(real, per_side)] + [
            (g, True) for g in rng.sample(generated, per_side)
        ]
        rng.shuffle(sample)
        labels = [f"R{i + 1:02d}" for i in range(len(sample))]
        records = "\n".join(
            f"{label}: {render(*record)}" for label, (record, _) in zip(labels, sample)
        )
        prompt = PROMPT.format(half=per_side, total=2 * per_side, records=records)
        verdict = model_cli.call(
            prompt,
            Verdict,
            log_dir,
            timeout=600,
            backend="gateway",
            cache_dir=cache_dir,
        )
        truth = {label for label, (_, is_generated) in zip(labels, sample) if is_generated}
        picked = set(verdict.generated)
        correct = sum(
            (label in picked) == (label in truth) for label in labels
        )  # each record judged once
        results.append(
            {
                "round": round_index,
                "records": len(labels),
                "accuracy": round(correct / len(labels), 4),
                "generated_found": len(picked & truth),
                "picked": len(picked),
                "clues": verdict.clues,
            }
        )
    accuracy = sum(r["accuracy"] for r in results) / len(results)
    return {"mean_accuracy": round(accuracy, 4), "rounds": results}
