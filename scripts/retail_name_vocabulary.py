"""Draft a larger retail customer name vocabulary with DeepSeek, for human review.

    .venv/bin/python scripts/retail_name_vocabulary.py

The tau2 retail seed has 30 first and 30 last names, which cannot supply tens of thousands
of customers without heavy repetition. DeepSeek drafts more names in the seed's style; the
script keeps only single capitalized ASCII words and writes the result with its provenance.
The reviewed file is committed, so builds read it and make no model calls.
"""

import argparse
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

from expander import model_cli
from expander.config import load_project_env

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "runs/tau2-upstream/data/tau2/domains/retail/db.json"
OUT = ROOT / "recipes/retail-name-vocabulary.json"
WORD = re.compile(r"[A-Z][a-z]{1,11}\Z")

PROMPT = """You are helping build a realistic synthetic customer table for a US online retailer.
The real table uses these {kind} names, an international mix typical of US customers:
{sample}
List {count} additional, different {kind} names in the same style and with a similar mix of
origins. Each must be a common real {kind} name, one word, ASCII letters only, capitalized,
with no spaces, hyphens, apostrophes or accents. Do not repeat any name above.
Return JSON {{"values": [...]}}."""

SHORT = """The same real table also has short {kind} names such as: {sample}.
List {count} additional, different common real {kind} names of {low} to {high} letters, in
the same style and mix of origins, ASCII letters only, capitalized, one word.
Return JSON {{"values": [...]}}."""


def clean(values, exclude):
    kept, seen = [], {name.casefold() for name in exclude}
    for value in values:
        value = value.strip()
        if WORD.fullmatch(value) and value.casefold() not in seen:
            kept.append(value)
            seen.add(value.casefold())
    return kept


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=150)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    load_project_env()
    seed = json.loads(SEED.read_text())
    result = {"version": 1, "reviewed": False, "provenance": {}}
    for kind, field in (("first", "first_name"), ("last", "last_name")):
        sample = sorted({u["name"][field] for u in seed["users"].values()})
        prompt = PROMPT.format(kind=kind, sample=", ".join(sample), count=args.count)
        batch = model_cli.call(
            prompt,
            model_cli.TextBatch,
            ROOT / "runs/name-vocabulary",
            timeout=300,
            backend="gateway",
            cache_dir=ROOT / "runs/cache",
        )
        added = clean(batch.values, sample)
        # Seed-style builds match the seed's name lengths, so short names need depth too,
        # or the few short names repeat far more often than in the seed.
        low, high = (2, 4) if kind == "last" else (3, 4)
        short_sample = [n for n in sample if low <= len(n) <= high]
        short_prompt = SHORT.format(
            kind=kind, sample=", ".join(short_sample), count=60, low=low, high=high
        )
        short = model_cli.call(
            short_prompt,
            model_cli.TextBatch,
            ROOT / "runs/name-vocabulary",
            timeout=300,
            backend="gateway",
            cache_dir=ROOT / "runs/cache",
        )
        added_short = [n for n in clean(short.values, sample + added) if low <= len(n) <= high]
        result[f"{field}s"] = sample + added + added_short
        result["provenance"][field] = {
            "seed_names": len(sample),
            "model_names_returned": len(batch.values) + len(short.values),
            "model_names_kept": len(added) + len(added_short),
            "prompt_sha256": [
                hashlib.sha256(text.encode()).hexdigest() for text in (prompt, short_prompt)
            ],
        }
    result["provenance"]["backend"] = "gateway"
    result["provenance"]["model"] = os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash")
    result["provenance"]["drafted"] = date.today().isoformat()
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print({k: len(result[f"{k}s"]) for k in ("first_name", "last_name")})


if __name__ == "__main__":
    main()
