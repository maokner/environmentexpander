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


def ask(prompt, output_model, log_dir, cache_dir, attempts=3):
    """A malformed reply, such as one with an extra field, is asked again; replies that
    validate are cached, so a rerun reuses them."""
    for attempt in range(attempts):
        try:
            return model_cli.call(
                prompt, output_model, log_dir, timeout=600, backend="gateway", cache_dir=cache_dir
            )
        except ValueError:
            if attempt == attempts - 1:
                raise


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


def render(user, orders, mask_personal=False):
    if mask_personal:
        # Leave out personal fields, which the seed fills with placeholders and a release
        # with real-world identities replaces on purpose; the identity judge covers them.
        def place(a):
            return {"city": a["city"], "state": a["state"], "country": a["country"]}

        user = {
            **{k: v for k, v in user.items() if k not in ("name", "email", "user_id")},
            "address": place(user["address"]),
        }
        orders = [
            {**{k: v for k, v in o.items() if k != "user_id"}, "address": place(o["address"])}
            for o in orders
        ]
    return json.dumps({"customer": user, "orders": orders}, separators=(",", ":"))


def judge(
    real,
    generated,
    *,
    rounds,
    per_side,
    seed,
    log_dir=None,
    cache_dir=None,
    mask_personal=False,
):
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
            f"{label}: {render(*record, mask_personal)}"
            for label, (record, _) in zip(labels, sample)
        )
        prompt = PROMPT.format(half=per_side, total=2 * per_side, records=records)
        verdict = ask(prompt, Verdict, log_dir, cache_dir)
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
    return {
        "mean_accuracy": round(accuracy, 4),
        "personal_fields_shown": not mask_personal,
        "rounds": results,
    }


class Flag(Model):
    label: str
    reason: str


class Flags(Model):
    flagged: list[Flag]


IDENTITY_PROMPT = """You are reviewing customer records exported from a US online retailer's
database, looking for synthetic, placeholder or fabricated entries. Check each record's
name, email address and mailing address, and whether they are consistent with each other
and with a real person and a real US address.
List every record that you believe is not a real customer, with a short reason. Do not list
records that look like real customers. It is fine to list none.
Return JSON {{"flagged": [{{"label": "R01", "reason": "..."}}]}}.

{records}"""


def identity_card(user):
    a = user["address"]
    street = ", ".join(x for x in (a["address1"], a["address2"]) if x)
    return f"{user['name']['first_name']} {user['name']['last_name']} | {user['email']} | {street}, {a['city']}, {a['state']} {a['zip']}"


def identity_judge(
    generated,
    controls,
    *,
    rounds,
    per_round,
    controls_per_round,
    seed,
    log_dir=None,
    cache_dir=None,
):
    """Can DeepSeek spot generated customers as fake from their name, email and address?

    Each round mixes ``per_round`` generated customers with ``controls_per_round`` known
    synthetic controls, such as an earlier release's placeholder identities, in random
    order, without saying how many are fake. The judge flags the records it believes are
    not real. The flag rate on generated customers measures realism; the rate on controls
    shows the judge can spot synthetic identities at all.
    """
    rng = random.Random(seed)
    results = []
    for round_index in range(rounds):
        sample = [(u, False) for u in rng.sample(generated, per_round)] + [
            (u, True) for u in rng.sample(controls, controls_per_round)
        ]
        rng.shuffle(sample)
        labels = [f"R{i + 1:02d}" for i in range(len(sample))]
        records = "\n".join(
            f"{label}: {identity_card(user)}" for label, (user, _) in zip(labels, sample)
        )
        verdict = ask(IDENTITY_PROMPT.format(records=records), Flags, log_dir, cache_dir)
        flagged = {f.label: f.reason for f in verdict.flagged}
        results.append(
            {
                "round": round_index,
                "generated_flagged": sum(
                    label in flagged for label, (_, c) in zip(labels, sample) if not c
                ),
                "controls_flagged": sum(
                    label in flagged for label, (_, c) in zip(labels, sample) if c
                ),
                "reasons_generated": [
                    flagged[label]
                    for label, (_, c) in zip(labels, sample)
                    if not c and label in flagged
                ],
                "reasons_controls": [
                    flagged[label]
                    for label, (_, c) in zip(labels, sample)
                    if c and label in flagged
                ],
            }
        )
    total = rounds * per_round
    return {
        "generated_flag_rate": round(sum(r["generated_flagged"] for r in results) / total, 4),
        "control_flag_rate": round(
            sum(r["controls_flagged"] for r in results) / (rounds * controls_per_round), 4
        ),
        "generated_per_round": per_round,
        "controls_per_round": controls_per_round,
        "rounds": results,
    }
