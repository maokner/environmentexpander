"""Draft a real-world customer identity vocabulary with DeepSeek, for review.

    .venv/bin/python scripts/retail_identity_vocabulary.py

The tau2 retail seed uses placeholder identities: 30 first and 30 last names, every email at
example.com and a suite number on every address. Generated customers should instead look
like a real US retailer's customers. DeepSeek drafts frequency-weighted first and last
names, the email providers and address formats US shoppers use, apartment and unit lines,
and house number lengths. Email and unit formats are templates over a fixed set of tokens,
checked here, so no model output is executed. The reviewed file is committed, so builds
read it and make no model calls.
"""

import argparse
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from pydantic import Field

from expander import model_cli
from expander.config import load_project_env
from expander.spec import Model

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "recipes/retail-identity-vocabulary.json"
LOG = ROOT / "runs/identity-vocabulary"
CACHE = ROOT / "runs/cache"
NAME = re.compile(r"(?:Mc|Mac|O'|De|Di|La|Le)?[A-Z][a-z]+\Z")
DOMAIN = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|net|org|me|us)\Z")
EMAIL_TOKENS = ("{first}", "{last}", "{f}", "{l}", "{yy}", "{yyyy}", "{n}")
EMAIL_PATTERN = re.compile(r"(?:\{(?:first|last|f|l|yy|yyyy|n)\}|[._])+\Z")
UNIT_PATTERN = re.compile(r"(?:Apt|Unit|Suite|Ste|#|Apt #|Fl|Bldg \{n\} Apt) ?\{n\}(?:\{L\})?\Z")


class Weighted(Model):
    value: str
    weight: float = Field(ge=0)


class WeightedBatch(Model):
    values: list[Weighted]


LAST = """List US surnames ranked {low} to {high} by frequency in the 2010 US Census, in
rank order, each with its approximate number of occurrences per 100,000 people.
Use the spelling people write on a mailing label, for example Garcia, Nguyen, O'Brien,
McDonald. Only real surnames; no repeats.
Return JSON {{"values": [{{"value": "Smith", "weight": 828}}]}}."""

FIRST = """List {count} common first names of {group}, most common first, each with the
approximate number of people per 100,000 US residents who have that first name.
Use the spelling people write on a mailing label: one capitalized word, no nicknames unless
they are the legal name people commonly use. Only real names; no repeats.
Return JSON {{"values": [{{"value": "James", "weight": 1600}}]}}."""

LAST_TAIL = """List {count} real US surnames beginning with {letter} that are moderately
common, roughly ranked 1,000 to 20,000 in the 2010 US Census, from a mix of origins such as
English, Irish, German, Italian, Polish, Scandinavian, Hispanic, Asian and African American.
Give each with its approximate occurrences per 100,000 people.
Use the spelling people write on a mailing label. Only real surnames; no repeats.
Return JSON {{"values": [{{"value": "Abbott", "weight": 12}}]}}."""

FIRST_TAIL = """List {count} real first names beginning with {letter} that US adults have,
less common than the top 200 names but still familiar, men's and women's, from a mix of
origins. Give each with the approximate number of people per 100,000 US residents who have
it. One capitalized word each. Only real names; no repeats.
Return JSON {{"values": [{{"value": "Abigail", "weight": 30}}]}}."""

RARE_LETTERS = set("QUXYZIOV")
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

FIRST_GROUPS = [
    "US women born 1940 to 1969",
    "US women born 1970 to 1989",
    "US women born 1990 to 2006",
    "US men born 1940 to 1969",
    "US men born 1970 to 1989",
    "US men born 1990 to 2006",
    "Hispanic and Latino Americans, men and women",
    "Asian Americans (Chinese, Indian, Vietnamese, Korean, Filipino, Japanese heritage), men and women, as written in the US",
    "Black Americans, men and women, names distinctive to that community",
    "Asian Americans who use a heritage first name as written in the US (Chinese, Korean, Vietnamese, Indian, Japanese), such as Wei, Priya, Minh or Hyun, men and women",
]

LAST_GROUP = """List the {count} most common surnames of {group} in the US, most common first,
each with its approximate occurrences per 100,000 US residents.
Use the spelling people write on a mailing label. Only real surnames; no repeats.
Return JSON {{"values": [{{"value": "Nguyen", "weight": 160}}]}}."""

LAST_GROUPS = [
    "Asian Americans (Chinese, Indian, Vietnamese, Korean, Filipino, Japanese heritage)",
]

DOMAINS = """For the customer table of a US online retailer, list the {count} email domains
its customers most commonly use, with each domain's approximate share of customers in
percent, including large webmail providers, US internet service providers and Apple domains.
Return JSON {{"values": [{{"value": "gmail.com", "weight": 40}}]}}."""

PATTERNS = """For the customer table of a US online retailer, list the ways customers form
the part of a personal email address before the @, with each pattern's approximate share of
customers in percent. Write each pattern only with these tokens and separators:
{{first}} first name, {{last}} last name, {{f}} first initial, {{l}} last initial,
{{yy}} two-digit birth year, {{yyyy}} four-digit birth year, {{n}} a 1 to 3 digit number,
and the separators . and _ . For example {{first}}.{{last}}, {{f}}{{last}}{{n}},
{{first}}{{yy}}. Give about {count} patterns that together cover most customers.
Return JSON {{"values": [{{"value": "{{first}}.{{last}}", "weight": 20}}]}}."""

UNITS = """For the shipping addresses of a US online retailer's customers, give the share of
addresses with a second address line, and the forms that line takes, each with its share
of all addresses in percent. Write each form with {{n}} for a number and optionally {{L}}
for a single letter, for example "Apt {{n}}", "Unit {{n}}", "#{{n}}", "Apt {{n}}{{L}}",
"Suite {{n}}". Use the value "none" for addresses with no second line.
Return JSON {{"values": [{{"value": "none", "weight": 70}}]}}."""

HOUSE = """For US residential street addresses, give the approximate share in percent of
house numbers with 1, 2, 3, 4 and 5 digits.
Return JSON {{"values": [{{"value": "1", "weight": 5}}]}}."""

# Review of the drafted file. Each removal names the entry and why it was removed.
REVIEW_REMOVALS = {
    "first_names": {
        **{
            name: "Not a real given name, or a fictional character"
            for name in ("Wra", "Hectorina", "Haroldine", "Quorra", "Quill", "Ura", "Xylia")
        },
        **{
            name: "A word or surname rather than a given name"
            for name in ("Tank", "Omega", "Unity", "Ursa", "Navarro", "Young")
        },
        "Hypatia": "Historical figure, not a name US adults have",
        "Thi": "Vietnamese middle name, rarely a given name",
    },
    "last_names": {
        **{
            name: "A first name, not a surname"
            for name in (
                "Evan",
                "Ivan",
                "Devin",
                "Jason",
                "Javier",
                "Luis",
                "Judy",
                "Tara",
                "Jakob",
                "Xander",
            )
        },
        **{name: "A word, not a surname" for name in ("Tester", "Harbor", "Jock")},
        **{
            name: "Same surname as the apostrophe or capitalized spelling already listed"
            for name in ("Oconnell", "Oneal", "Okeefe", "Ohara", "Macdonald")
        },
    },
    "email_domains": {},
}


def draft(prompt, attempts=4):
    """A malformed reply is retried; successful replies are cached."""
    for attempt in range(attempts):
        try:
            batch = model_cli.call(prompt, WeightedBatch, LOG, timeout=600, cache_dir=CACHE)
            return prompt, batch.values
        except ValueError:
            if attempt == attempts - 1:
                raise


def spelled(value):
    """McGee, not Mcgee: the model writes both."""
    value = value.strip()
    return re.sub(r"\AMc([a-z])", lambda m: "Mc" + m.group(1).upper(), value)


def merge(batches, valid, tail=()):
    """Keep valid values. A value drafted in several ranked batches keeps its largest
    weight; long-tail batches only add values the ranked batches do not have, because their
    weights for common names are less reliable."""
    kept, rejected = {}, []
    for is_tail, group in ((False, batches), (True, tail)):
        ranked = set(kept)
        for values in group:
            for entry in values:
                value = spelled(entry.value)
                if not valid(value) or entry.weight <= 0:
                    rejected.append(value)
                elif not (is_tail and value in ranked):
                    kept[value] = max(kept.get(value, 0), round(entry.weight, 3))
    return kept, rejected


def shares(entries):
    total = sum(entries.values())
    return {k: round(v / total, 5) for k, v in sorted(entries.items(), key=lambda kv: -kv[1])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--last-names", type=int, default=2000)
    parser.add_argument("--band", type=int, default=200)
    parser.add_argument("--first-per-group", type=int, default=150)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    load_project_env()
    prompts = {
        "last": [
            LAST.format(low=low, high=min(low + args.band - 1, args.last_names))
            for low in range(1, args.last_names + 1, args.band)
        ],
        "first": [FIRST.format(count=args.first_per_group, group=g) for g in FIRST_GROUPS],
        "first_tail": [
            FIRST_TAIL.format(count=20 if letter in RARE_LETTERS else 50, letter=letter)
            for letter in LETTERS
        ],
        "last_groups": [LAST_GROUP.format(count=150, group=g) for g in LAST_GROUPS],
        "last_tail": [
            LAST_TAIL.format(count=30 if letter in RARE_LETTERS else 120, letter=letter)
            for letter in LETTERS
        ],
        "domains": [DOMAINS.format(count=25)],
        "patterns": [PATTERNS.format(count=20)],
        "units": [UNITS.format()],
        "house": [HOUSE.format()],
    }
    with ThreadPoolExecutor(8) as pool:
        drafted = {kind: list(pool.map(draft, texts)) for kind, texts in prompts.items()}
    values = {kind: [v for _, v in results] for kind, results in drafted.items()}
    print({kind: [len(v) for v in batches] for kind, batches in values.items()})
    last, last_rejected = merge(
        values["last"] + values["last_groups"], NAME.fullmatch, values["last_tail"]
    )
    first, first_rejected = merge(values["first"], NAME.fullmatch, values["first_tail"])
    domains, domain_rejected = merge(values["domains"], DOMAIN.fullmatch)
    patterns, pattern_rejected = merge(
        values["patterns"],
        lambda p: EMAIL_PATTERN.fullmatch(p) and ("{first}" in p or "{last}" in p),
    )
    units, unit_rejected = merge(
        values["units"], lambda u: u == "none" or UNIT_PATTERN.fullmatch(u)
    )
    house, house_rejected = merge(values["house"], lambda d: d in {"1", "2", "3", "4", "5"})
    for field, entries in (
        ("first_names", first),
        ("last_names", last),
        ("email_domains", domains),
    ):
        for value in REVIEW_REMOVALS[field]:
            entries.pop(value, None)
    result = {
        "version": 1,
        "reviewed": False,
        "first_names": shares(first),
        "last_names": shares(last),
        "email_domains": shares(domains),
        "email_patterns": shares(patterns),
        "address2_forms": shares(units),
        "house_number_digits": shares(house),
        "review": REVIEW_REMOVALS,
        "provenance": {
            "backend": "gateway",
            "model": os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash"),
            "drafted": date.today().isoformat(),
            "prompt_sha256": {
                kind: [hashlib.sha256(p.encode()).hexdigest() for p, _ in results]
                for kind, results in drafted.items()
            },
            "rejected_by_format": {
                "first_names": first_rejected,
                "last_names": last_rejected,
                "email_domains": domain_rejected,
                "email_patterns": pattern_rejected,
                "address2_forms": unit_rejected,
                "house_number_digits": house_rejected,
            },
            "weights": "Each value's share of its list. Name weights are the model's per-100,000 estimates, normalized; a name drafted in several groups keeps its largest estimate.",
        },
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(
        {
            k: len(result[k])
            for k in (
                "first_names",
                "last_names",
                "email_domains",
                "email_patterns",
                "address2_forms",
                "house_number_digits",
            )
        }
    )


if __name__ == "__main__":
    main()
