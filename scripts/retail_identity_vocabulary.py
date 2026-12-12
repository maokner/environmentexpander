"""Draft a real-world customer identity vocabulary with DeepSeek, for review.

    .venv/bin/python scripts/retail_identity_vocabulary.py --reviewed

The tau2 retail seed uses placeholder identities: 30 first and 30 last names, every email at
example.com and a suite number on every address. Generated customers should instead look
like a real US retailer's customers. DeepSeek drafts frequency-weighted first and last
names, the email providers and address formats US shoppers use, apartment and unit lines,
and house number lengths.

Names keep where they come from. Each first name gets a profile of the race and ethnicity
and the birth decades of the people who have it, and each surname the race and ethnicity
of the people who have it, as in name-by-race research data and the 2010 Census surname
table. Generation draws a heritage group and a birth decade, then a first name and a
surname from that group, so names go together as real ones do and email birth years fit
the first name. Regional internet providers carry the states they serve, and email handles
and nicknames come from reviewed word lists.

Email and unit formats are templates over a fixed set of tokens, checked here, so no model
output is executed. Every prompt's reply is cached under runs/cache, so re-running the
script only pays for new prompts. ``--reviewed`` marks the output reviewed once the
removals in ``REVIEW_REMOVALS`` reflect a review of the draft. The reviewed file is
committed, so builds read it and make no model calls.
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
EMAIL_PATTERN = re.compile(r"(?:\{(?:first|last|f|l|nick|word|yy|yyyy|n)\}|[._])+\Z")
UNIT_PATTERN = re.compile(r"(?:Apt|Unit|Suite|Ste|#|Apt #|Fl|Bldg \{n\} Apt) ?\{n\}(?:\{L\})?\Z")
HANDLE = re.compile(r"[a-z]{3,14}\Z")
NICK = re.compile(r"[a-z]{2,12}\Z")
GROUPS = ("white", "hispanic", "black", "asian", "other")
DECADES = ("1940s", "1950s", "1960s", "1970s", "1980s", "1990s", "2000s")
# USPS codes of the 50 states and DC.
STATES = set(
    re.findall(
        r"[A-Z]{2}",
        "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV "
        "NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY",
    )
)


class Weighted(Model):
    value: str
    weight: float = Field(ge=0)


class WeightedBatch(Model):
    values: list[Weighted]


class FirstProfile(Model):
    name: str
    white: float = Field(ge=0, le=100)
    hispanic: float = Field(ge=0, le=100)
    black: float = Field(ge=0, le=100)
    asian: float = Field(ge=0, le=100)
    other: float = Field(ge=0, le=100)
    born_1940s: float = Field(ge=0, le=100)
    born_1950s: float = Field(ge=0, le=100)
    born_1960s: float = Field(ge=0, le=100)
    born_1970s: float = Field(ge=0, le=100)
    born_1980s: float = Field(ge=0, le=100)
    born_1990s: float = Field(ge=0, le=100)
    born_2000s: float = Field(ge=0, le=100)


class FirstProfiles(Model):
    values: list[FirstProfile]


class LastProfile(Model):
    name: str
    white: float = Field(ge=0, le=100)
    hispanic: float = Field(ge=0, le=100)
    black: float = Field(ge=0, le=100)
    asian: float = Field(ge=0, le=100)
    other: float = Field(ge=0, le=100)


class LastProfiles(Model):
    values: list[LastProfile]


class Nickname(Model):
    name: str
    nicknames: list[str]


class Nicknames(Model):
    values: list[Nickname]


class Region(Model):
    domain: str
    national: bool
    states: list[str]
    footprint_share: float = Field(ge=0, le=100)


class Regions(Model):
    values: list[Region]


class UnitNumber(Model):
    form: str
    one_digit: float = Field(ge=0)
    two_digit: float = Field(ge=0)
    three_digit: float = Field(ge=0)
    four_digit: float = Field(ge=0)
    maximum: int = Field(ge=1)


class UnitNumbers(Model):
    values: list[UnitNumber]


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
    "Hispanic and Latino Americans (Mexican, Puerto Rican, Cuban, Salvadoran, Dominican and other heritage)",
    "Black Americans, including surnames distinctive to that community and to Caribbean and African immigrants",
]

DOMAINS = """For the customer table of a US online retailer, list the {count} email domains
its customers most commonly use, with each domain's approximate share of customers in
percent, including large webmail providers, US internet service providers and Apple domains.
Return JSON {{"values": [{{"value": "gmail.com", "weight": 40}}]}}."""

PATTERNS = """For the customer table of a US online retailer, list the ways customers form
the part of a personal email address before the @, with each pattern's approximate share of
customers in percent. Many addresses use the name, and some use a nickname or a word chosen
as a handle instead. Write each pattern only with these tokens and separators:
{{first}} first name, {{last}} last name, {{f}} first initial, {{l}} last initial,
{{nick}} a common nickname of the first name (bill for William), {{word}} a word chosen as a
handle (a hobby, animal or favorite thing, such as runner or bluejay),
{{yy}} two-digit birth year, {{yyyy}} four-digit birth year, {{n}} a 1 to 3 digit number,
and the separators . and _ . For example {{first}}.{{last}}, {{f}}{{last}}{{n}},
{{first}}{{yy}}, {{nick}}{{last}}, {{word}}{{n}}. Give about {count} patterns that together
cover almost all customers, with shares that sum to 100.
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

FIRST_PROFILE = """For each first name below, estimate two distributions for the US
residents born 1940 to 2006 who have it, each in percent.
Race and ethnicity, as in first-name-by-race research data built from mortgage
applications: white (non-Hispanic white), hispanic (Hispanic or Latino of any race), black
(non-Hispanic Black), asian (Asian or Pacific Islander), other (multiracial, American Indian
and other). These five sum to 100.
Birth decade, as in Social Security baby name data: born_1940s, born_1950s, born_1960s,
born_1970s, born_1980s, born_1990s and born_2000s (born 2000 to 2006). These seven sum to 100.
Give one entry per name, using the name exactly as written.
Names: {names}.
Return JSON {{"values": [{{"name": "Linda", "white": 86, "hispanic": 7, "black": 5,
"asian": 1, "other": 1, "born_1940s": 36, "born_1950s": 37, "born_1960s": 17,
"born_1970s": 6, "born_1980s": 2, "born_1990s": 1, "born_2000s": 1}}]}}."""

LAST_PROFILE = """For each US surname below, estimate the race and ethnicity of the people
who have it, in percent, as in the 2010 US Census surname table: white (non-Hispanic white),
hispanic (Hispanic or Latino of any race), black (non-Hispanic Black), asian (Asian or
Pacific Islander), other (multiracial, American Indian and other). The five sum to 100.
Give one entry per surname, using the surname exactly as written.
Surnames: {names}.
Return JSON {{"values": [{{"name": "Garcia", "white": 5, "hispanic": 92, "black": 1,
"asian": 1, "other": 1}}]}}."""

DEMOGRAPHICS = """For the adult customers, age 20 and over, of a US online retailer, give
their approximate shares in percent by race and ethnicity, using exactly these values:
white (non-Hispanic white), hispanic (Hispanic or Latino of any race), black (non-Hispanic
Black), asian (Asian or Pacific Islander), other (multiracial, American Indian and other).
Return JSON {{"values": [{{"value": "white", "weight": 60}}]}}."""

BIRTH_DECADES = """For the adult customers of a US online retailer who were born 1940 to
2006, give their approximate shares in percent by birth decade, using exactly these values:
1940s, 1950s, 1960s, 1970s, 1980s, 1990s, 2000s (born 2000 to 2006).
Return JSON {{"values": [{{"value": "1980s", "weight": 18}}]}}."""

HANDLES = """List the {count} words or short compounds that US adults most often use as the
main part of a personal email address that is not based on their name, such as hobbies,
sports, animals, music, nature and favorite things, for example runner, bluejay, sunshine,
guitarguy or beachlover, each with its approximate share in percent of such addresses.
Each 3 to 14 lowercase ASCII letters, no digits, no brand, team or product names, nothing
offensive, and no names of people.
Return JSON {{"values": [{{"value": "sunshine", "weight": 2}}]}}."""

NICKNAMES = """For each first name below, list the nicknames or short forms that US adults
with that name commonly use in a personal email address, such as bill and will for William,
or kate and katie for Katherine. Give an empty list when there is none. Lowercase ASCII
letters only, and never the full name itself.
Names: {names}.
Return JSON {{"values": [{{"name": "William", "nicknames": ["bill", "will"]}}]}}."""

DOMAIN_REGIONS = """These email domains are used by customers of a US online retailer.
The domain of an internet service provider, such as optonline.net, bellsouth.net,
comcast.net or sbcglobal.net, is used mainly by that provider's home internet customers, so
its users live where the provider offered home internet service when it gave out these
addresses, even if the provider is large. Webmail domains such as gmail.com can be used by
anyone. For each domain, say whether anyone in the US could use it (national true) or it
belongs to an internet service provider (national false). For a provider's domain, list the
two-letter codes of the US states, and DC, where it offered home internet service, and the
approximate share in percent of US residents who live in those states.
Domains: {domains}.
Return JSON {{"values": [{{"domain": "optonline.net", "national": false, "states": ["NY",
"NJ", "CT"], "footprint_share": 10}}]}}."""

UNIT_NUMBERS = """For US residential mailing addresses whose second line takes each of these
forms, give the share in percent of unit numbers with one, two, three and four digits, and
the largest number commonly seen. In a floor form the number is the floor; in a building and
apartment form give the apartment number. Forms: {forms}.
Return JSON {{"values": [{{"form": "Apt {{n}}", "one_digit": 30, "two_digit": 35,
"three_digit": 30, "four_digit": 5, "maximum": 2400}}]}}."""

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
        "El": "Moorish American name element used in hyphenated surnames, not alone",
        "Sainte": "Part of compound surnames such as Sainte-Marie, not a surname alone",
    },
    "email_domains": {
        "googlemail.com": "Gmail's domain in the UK and Germany; US accounts use gmail.com",
    },
    "email_patterns": {
        "{first}": "A bare first name is long taken at every large email provider",
        "{word}": "A bare common word is long taken at every large email provider",
    },
    "email_handles": {
        "jedi": "A film franchise's trademark",
        "yoda": "A film franchise's character",
        "gypsy": "An ethnic slur",
    },
    "nicknames": {
        name: dict.fromkeys(nicks.split(), "Rare, foreign or invented as this name's nickname")
        for name, nicks in {
            "Alyssa": "al",
            "Amber": "am",
            "Amy": "ames",
            "Angelica": "jelly",
            "Arturo": "turbo",
            "Ashley": "ashie",
            "Austin": "aus austy",
            "Barry": "baz",
            "Blake": "blakey",
            "Bonnie": "bon",
            "Bruce": "brucey",
            "Cameron": "camy",
            "Chelsea": "chel",
            "Cindy": "cin",
            "Connie": "con",
            "Cory": "core",
            "Craig": "craiger",
            "Dale": "daley",
            "Damon": "dam",
            "Darius": "dare",
            "Darnell": "darn",
            "Dawn": "dawnie",
            "Derek": "derrek",
            "Derrick": "derrek",
            "Ebony": "eb",
            "Ethan": "eth",
            "Gail": "gabby",
            "Gary": "gaz",
            "Haley": "hal",
            "Hannah": "hans",
            "Heather": "heath",
            "Jacob": "jakey",
            "Jake": "jakey",
            "Jamal": "jam",
            "Jared": "jare",
            "John": "jake",
            "Joshua": "joshie",
            "Justin": "just",
            "Kayla": "kaykay",
            "Keisha": "key",
            "Keith": "keithy",
            "Kyle": "ky",
            "Larry": "lar",
            "Lauren": "laur",
            "Logan": "logi",
            "Lois": "lo",
            "Lori": "lor",
            "Luke": "lukey",
            "Margaret": "daisey daisy",
            "Marta": "mart",
            "Phyllis": "phyll",
            "Rachel": "rache",
            "Randy": "rand",
            "Richard": "dick",
            "Rocio": "ro",
            "Ryan": "ry",
            "Sara": "sare",
            "Sean": "shawny",
            "Seth": "sethy",
            "Sheila": "she",
            "Shirley": "shirls",
            "Tanner": "tan",
            "Todd": "toddy",
            "Tracy": "tray",
            "Wanda": "wand",
            "Yolanda": "yoyo",
            "Zachary": "zachy",
        }.items()
    },
}

# Reviewed corrections to drafted values, each with its reason.
REVIEW_OVERRIDES = {
    "unit_numbers": {
        "Fl {n}": (
            {"digits": {"1": 0.6, "2": 0.4}, "maximum": 40},
            "Residential floor lines rarely go above the 40th floor",
        ),
        "Suite {n}": (
            {"digits": {"3": 0.85, "4": 0.1, "2": 0.05}, "maximum": 4999},
            "Suite numbers are mostly 100 to 999",
        ),
        "Ste {n}": (
            {"digits": {"3": 0.85, "4": 0.1, "2": 0.05}, "maximum": 4999},
            "Suite numbers are mostly 100 to 999",
        ),
        "Apt {n}{L}": (
            {"digits": {"1": 0.45, "2": 0.5, "3": 0.05}, "maximum": 120},
            "A number and letter unit such as 12B names a floor and a door, so the number is small",
        ),
        "Apt {n}": (
            {"digits": {"1": 0.3, "2": 0.45, "3": 0.22, "4": 0.03}, "maximum": 6999},
            "Four-digit apartment numbers name high floors, up to about the 69th",
        ),
        "#{n}": (
            {"digits": {"1": 0.35, "2": 0.4, "3": 0.22, "4": 0.03}, "maximum": 6999},
            "Four-digit apartment numbers name high floors, up to about the 69th",
        ),
        "Unit {n}": (
            {"digits": {"1": 0.2, "2": 0.35, "3": 0.4, "4": 0.05}, "maximum": 4999},
            "Four-digit unit numbers are uncommon",
        ),
    },
    "email_domain_regions": {
        "earthlink.net": "EarthLink sold dial-up and email service nationwide, not only where it "
        "offered home internet",
    },
}


def draft(prompt, schema=WeightedBatch, attempts=4):
    """A malformed reply is retried; successful replies are cached."""
    for attempt in range(attempts):
        try:
            batch = model_cli.call(prompt, schema, LOG, timeout=600, cache_dir=CACHE)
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


def normalized(values, groups, digits=4):
    """Each group of percentages as shares; ``None`` unless each sums to roughly 100."""
    result = {}
    for keys in groups:
        total = sum(values[k] for k in keys)
        if not 80 <= total <= 120:
            return None
        result.update({k.removeprefix("born_"): round(values[k] / total, digits) for k in keys})
    return result


def profiles(names, template, schema, keys, pool, size, passes=3):
    """Profile every name in batches; names the model skips or garbles are asked again in
    later, smaller batches. Returns the profiles, the prompts used and the names left out."""
    found, prompts, pending = {}, [], sorted(names)
    for attempt in range(passes):
        batch_size = max(10, size // (2**attempt))
        batches = [pending[i : i + batch_size] for i in range(0, len(pending), batch_size)]
        texts = [template.format(names=", ".join(batch)) for batch in batches]
        prompts += texts
        for batch, (_, values) in zip(batches, pool.map(lambda t: draft(t, schema), texts)):
            wanted = set(batch)
            for entry in values:
                profile = normalized(entry.model_dump(), keys)
                if entry.name in wanted and profile is not None:
                    found[entry.name] = profile
        pending = [n for n in pending if n not in found]
        if not pending:
            break
    return found, prompts, pending


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--last-names", type=int, default=2000)
    parser.add_argument("--band", type=int, default=200)
    parser.add_argument("--first-per-group", type=int, default=150)
    parser.add_argument("--nicknamed", type=int, default=400)
    parser.add_argument("--handles", type=int, default=200)
    parser.add_argument("--reviewed", action="store_true")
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
        "patterns": [PATTERNS.format(count=24)],
        "units": [UNITS.format()],
        "house": [HOUSE.format()],
        "groups": [DEMOGRAPHICS.format()],
        "decades": [BIRTH_DECADES.format()],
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
            lambda p: (
                EMAIL_PATTERN.fullmatch(p)
                and any(t in p for t in ("{first}", "{last}", "{nick}", "{word}"))
            ),
        )
        units, unit_rejected = merge(
            values["units"], lambda u: u == "none" or UNIT_PATTERN.fullmatch(u)
        )
        house, house_rejected = merge(values["house"], lambda d: d in {"1", "2", "3", "4", "5"})
        groups, group_rejected = merge(values["groups"], lambda g: g in GROUPS)
        decades, decade_rejected = merge(values["decades"], lambda d: d in DECADES)
        assert set(groups) == set(GROUPS) and set(decades) == set(DECADES), (groups, decades)
        for field, entries in (
            ("first_names", first),
            ("last_names", last),
            ("email_domains", domains),
            ("email_patterns", patterns),
        ):
            for value in REVIEW_REMOVALS[field]:
                entries.pop(value, None)

        # Where each name comes from: heritage group and birth decade.
        first_profiles, first_prompts, first_missing = profiles(
            first,
            FIRST_PROFILE,
            FirstProfiles,
            (GROUPS, tuple(f"born_{d}" for d in DECADES)),
            pool,
            50,
        )
        last_profiles, last_prompts, last_missing = profiles(
            last, LAST_PROFILE, LastProfiles, (GROUPS,), pool, 80
        )
        first_profiles = {
            name: {
                "groups": {g: p[g] for g in GROUPS},
                "decades": {d: p[d] for d in DECADES},
            }
            for name, p in first_profiles.items()
        }
        for name in first_missing:
            first.pop(name)
        for name in last_missing:
            last.pop(name)

        # Nicknames for the most common first names, and handle words.
        common = sorted(first, key=lambda n: -first[n])[: args.nicknamed]
        nick_prompts = [
            NICKNAMES.format(names=", ".join(common[i : i + 100]))
            for i in range(0, len(common), 100)
        ]
        nicknames, nick_rejected = {}, []
        for _, entries in pool.map(lambda t: draft(t, Nicknames), nick_prompts):
            for entry in entries:
                if entry.name not in first:
                    continue
                kept = []
                for nick in entry.nicknames:
                    nick = nick.strip().lower()
                    if (
                        NICK.fullmatch(nick)
                        and nick != entry.name.lower()
                        and nick not in REVIEW_REMOVALS["nicknames"].get(entry.name, {})
                    ):
                        kept.append(nick)
                    else:
                        nick_rejected.append(f"{entry.name}:{nick}")
                if kept:
                    nicknames[entry.name] = sorted(set(kept))
        handle_prompt = HANDLES.format(count=args.handles)
        _, drafted_handles = draft(handle_prompt)
        surnames = {n.lower() for n in last} | {n.lower() for n in first}
        handles, handle_rejected = {}, []
        for entry in drafted_handles:
            word = entry.value.strip().lower()
            if (
                HANDLE.fullmatch(word)
                and entry.weight > 0
                and word not in surnames
                and word not in REVIEW_REMOVALS["email_handles"]
            ):
                handles[word] = max(handles.get(word, 0), entry.weight)
            else:
                handle_rejected.append(word)

        # Regional internet providers and the states they serve.
        region_prompt = DOMAIN_REGIONS.format(domains=", ".join(domains))
        _, drafted_regions = draft(region_prompt, Regions)
        regions, region_rejected = {}, []
        for entry in drafted_regions:
            states = sorted({s.strip().upper() for s in entry.states})
            if (
                entry.domain not in domains
                or entry.national
                or entry.domain in REVIEW_OVERRIDES["email_domain_regions"]
            ):
                continue
            if states and set(states) <= STATES and 0 < entry.footprint_share < 100:
                regions[entry.domain] = {
                    "states": states,
                    "footprint_share": round(entry.footprint_share / 100, 4),
                }
            else:
                region_rejected.append(entry.domain)

        # Number ranges for each second address line form.
        forms = [f for f in units if f != "none"]
        unit_prompt = UNIT_NUMBERS.format(forms=", ".join(f'"{f}"' for f in forms))
        _, drafted_units = draft(unit_prompt, UnitNumbers)
        unit_numbers = {}
        for entry in drafted_units:
            if entry.form not in forms:
                continue
            digits = {
                str(i + 1): getattr(entry, key)
                for i, key in enumerate(("one_digit", "two_digit", "three_digit", "four_digit"))
                if getattr(entry, key) > 0 and 10**i <= entry.maximum
            }
            unit_numbers[entry.form] = {"digits": shares(digits), "maximum": entry.maximum}
        for form, (override, reason) in REVIEW_OVERRIDES["unit_numbers"].items():
            unit_numbers[form] = {**unit_numbers.get(form, {}), **override, "review": reason}
        missing_forms = set(forms) - set(unit_numbers)
        assert not missing_forms, missing_forms

    result = {
        "version": 2,
        "reviewed": args.reviewed,
        "first_names": shares(first),
        "last_names": shares(last),
        "first_name_profiles": dict(sorted(first_profiles.items())),
        "last_name_groups": dict(sorted(last_profiles.items())),
        "groups": shares(groups),
        "birth_decades": {d: shares(decades)[d] for d in DECADES},
        "email_domains": shares(domains),
        "email_domain_regions": regions,
        "email_patterns": shares(patterns),
        "email_handles": shares(handles),
        "nicknames": dict(sorted(nicknames.items())),
        "address2_forms": shares(units),
        "unit_numbers": unit_numbers,
        "house_number_digits": shares(house),
        "review": REVIEW_REMOVALS,
        "review_overrides": REVIEW_OVERRIDES,
        "provenance": {
            "backend": "gateway",
            "model": os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash"),
            "drafted": date.today().isoformat(),
            "prompt_sha256": {
                **{
                    kind: [hashlib.sha256(p.encode()).hexdigest() for p, _ in results]
                    for kind, results in drafted.items()
                },
                **{
                    kind: [hashlib.sha256(p.encode()).hexdigest() for p in texts]
                    for kind, texts in (
                        ("first_profiles", first_prompts),
                        ("last_profiles", last_prompts),
                        ("nicknames", nick_prompts),
                        ("handles", [handle_prompt]),
                        ("domain_regions", [region_prompt]),
                        ("unit_numbers", [unit_prompt]),
                    )
                },
            },
            "rejected_by_format": {
                "first_names": first_rejected,
                "last_names": last_rejected,
                "email_domains": domain_rejected,
                "email_patterns": pattern_rejected,
                "address2_forms": unit_rejected,
                "house_number_digits": house_rejected,
                "groups": group_rejected,
                "birth_decades": decade_rejected,
                "nicknames": nick_rejected,
                "email_handles": handle_rejected,
                "email_domain_regions": region_rejected,
            },
            "left_out_without_profile": {"first_names": first_missing, "last_names": last_missing},
            "weights": "Each value's share of its list. Name weights are the model's per-100,000 estimates, normalized; a name drafted in several groups keeps its largest estimate. Name profiles are the model's estimates of name-by-race data (first names), the 2010 Census surname table (surnames) and Social Security birth-decade data (first names), as shares.",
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
                "email_domain_regions",
                "email_patterns",
                "email_handles",
                "nicknames",
                "address2_forms",
                "house_number_digits",
            )
        }
    )


if __name__ == "__main__":
    main()
