"""Draft a larger retail address vocabulary with DeepSeek, for human review.

    .venv/bin/python scripts/retail_geography_vocabulary.py

The tau2 retail seed puts 500 customers in 20 cities on 20 street names. A population of
tens of thousands drawn from those lists alone puts about a thousand customers on each
street name. DeepSeek drafts more cities in the seed's states, with populations and 3-digit
ZIP prefixes, and more street names that use the seed's street suffixes. The script keeps
only cities whose prefixes fall in the state's USPS range and street names with a seed
suffix, and writes the result with its provenance. Seed cities keep the ZIP prefixes the
seed uses. The reviewed file is committed, so builds read it and make no model calls.
"""

import argparse
import hashlib
import json
import os
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from pydantic import Field

from expander import model_cli
from expander.config import load_project_env
from expander.spec import Model

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "runs/tau2-upstream/data/tau2/domains/retail/db.json"
OUT = ROOT / "recipes/retail-geography-vocabulary.json"
CITY = re.compile(r"[A-Z][a-z]+(?: [A-Z][a-z]+){0,2}\Z")
WORD = re.compile(r"[A-Z][a-z]+(?: [A-Z][a-z]+)?\Z")

# USPS 3-digit ZIP prefix ranges for the seed's states, inclusive.
ZIP_RANGES = {
    "AZ": [(850, 865)],
    "CA": [(900, 961)],
    "CO": [(800, 816)],
    "DC": [(200, 205)],
    "FL": [(320, 349)],
    "IL": [(600, 629)],
    "IN": [(460, 479)],
    "NC": [(270, 289)],
    "NY": [(100, 149)],
    "OH": [(430, 459)],
    "PA": [(150, 196)],
    "TX": [(733, 733), (750, 799), (885, 885)],
    "WA": [(980, 994)],
}


class City(Model):
    city: str
    population: int = Field(ge=0)
    zip_prefixes: list[str]


class StateCities(Model):
    cities: list[City]


CITIES = """You are helping build a realistic synthetic customer table for a US online retailer.
List the {count} most populous real cities and towns in {state} (state code), largest first,
including {seed_cities}.
For each give the city name as it appears in a postal address, its approximate population,
and the 3-digit ZIP code prefixes its addresses use.
Return JSON {{"cities": [{{"city": "...", "population": 123456, "zip_prefixes": ["787"]}}]}}."""

STREETS = """The same table uses street names such as: {sample}.
List {count} additional, different words that commonly name US streets, such as trees,
landscape features, presidents, local landmarks and old family names, spread across the
whole alphabet. Give only the word, without Street, Avenue or any other suffix: for example
Walnut, Ridge, Lincoln, Mill. One capitalized ASCII word each, no first names of people.
Do not repeat any word above.
Return JSON {{"values": [...]}}."""


class CityZips(Model):
    city: str
    zip_codes: list[str]


class StateZips(Model):
    cities: list[CityZips]


ZIPS = """For each of these cities and towns in {state} (state code), list the real 5-digit
ZIP codes that residential mailing addresses in that city use, up to {count} per city,
most populous first. Only ZIP codes that exist; no PO box only or unique business ZIP codes.
Cities: {cities}.
Return JSON {{"cities": [{{"city": "...", "zip_codes": ["78701"]}}]}}."""

SUFFIXES_PER_WORD = 2

# Human review of the drafted file. Each removal names the entry and why it was removed.
REVIEW_REMOVALS = {
    "cities": {
        "DC": {
            "Leesburg": "Virginia city; DC has only Washington",
            "Reston": "Virginia community; DC has only Washington",
        },
        "NY": {
            name: "Town government, not a postal city; its population would overweight it"
            for name in (
                "Hempstead",
                "Brookhaven",
                "Islip",
                "Oyster Bay",
                "North Hempstead",
                "Babylon",
                "Ramapo",
            )
        },
    },
    "zip_codes": {
        "DC": {
            **{
                z: "Unique ZIP code of an institution or federal agency, not residential"
                for z in [
                    "20045",
                    "20049",
                    "20052",
                    "20053",
                    "20057",
                    "20059",
                    "20060",
                    "20064",
                    "20066",
                    "20068",
                    "20071",
                    "20073",
                    "20080",
                    "20090",
                    "20202",
                    "20204",
                    "20220",
                    "20228",
                ]
            },
        },
    },
    "street_words": {
        **{
            word: "Modern first name, rare as a street name"
            for word in [
                "Rachel",
                "Rebecca",
                "Sonia",
                "Vivian",
                "Tiffany",
                "Shirley",
                "Shelley",
                "Lindsay",
                "Tracy",
                "Dana",
                "Gary",
                "Zachary",
                "Michael",
                "Angel",
                "Gerald",
                "Marvin",
                "Oscar",
                "Kyle",
            ]
        },
        **{
            word: "Is itself a street type, so it would make names such as Lane Lane"
            for word in ["Lane", "Circle", "Pointe", "Plaza", "Parkway", "Trail", "Terrace"]
        },
        **{
            word: "Unusual as a residential street name"
            for word in [
                "Viper",
                "Trojan",
                "Orpheus",
                "Peverly",
                "Parlin",
                "Meagher",
                "Mulligan",
                "Comet",
                "Mink",
                "Bark",
                "Gravel",
                "Grass",
                "Cone",
                "Tunnel",
                "Toll",
                "Parcel",
                "Seventh",
                "Lumber",
                "Cattle",
                "Horse",
                "Coal",
                "Dock",
                "Corner",
                "Edge",
                "Middle",
                "Ring",
                "Rush",
                "Nova",
                "Omega",
                "Mercury",
                "Luna",
                "Thunder",
                "Storm",
                "Peddler",
                "Trapper",
                "Traveler",
                "Fall",
                "March",
                "Hugh",
                "Sonoma",
                "Serpentine",
                "Nectar",
                "Burgundy",
                "Cinnamon",
                "Pumpkin",
            ]
        },
    },
}


def prefix_in_state(prefix, state):
    return bool(re.fullmatch(r"\d{3}", prefix)) and any(
        low <= int(prefix) <= high for low, high in ZIP_RANGES[state]
    )


def street_suffix(street):
    return street.rsplit(" ", 1)[-1] if " " in street else ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities-per-state", type=int, default=40)
    parser.add_argument("--streets", type=int, default=200)
    parser.add_argument("--zips-per-city", type=int, default=40)
    parser.add_argument("--output", type=Path, default=OUT)
    args = parser.parse_args()
    load_project_env()
    seed = json.loads(SEED.read_text())
    homes = [u["address"] for u in seed["users"].values()]
    addresses = homes + [o["address"] for o in seed["orders"].values()]
    seed_prefixes = {}
    for a in addresses:
        seed_prefixes.setdefault((a["state"], a["city"]), set()).add(a["zip"][:3])
    states = sorted({state for state, _ in seed_prefixes})
    assert set(states) <= set(ZIP_RANGES), set(states) - set(ZIP_RANGES)
    log = ROOT / "runs/geography-vocabulary"
    cache = ROOT / "runs/cache"
    result = {"version": 1, "reviewed": False, "states": {}, "provenance": {"prompts": {}}}
    rejected = Counter()
    for state in states:
        seed_cities = sorted(city for s, city in seed_prefixes if s == state)
        prompt = CITIES.format(
            count=args.cities_per_state, state=state, seed_cities=", ".join(seed_cities)
        )
        drafted = model_cli.call(
            prompt, StateCities, log, timeout=300, backend="gateway", cache_dir=cache
        )
        kept = {}
        for entry in drafted.cities:
            name = entry.city.strip()
            if name in seed_cities:
                prefixes = sorted(seed_prefixes[(state, name)])
            else:
                prefixes = sorted({p for p in entry.zip_prefixes if prefix_in_state(p, state)})
                if not CITY.fullmatch(name):
                    rejected["city_name_format"] += 1
                    continue
                if not prefixes:
                    rejected["zip_prefix_outside_state"] += 1
                    continue
            if name in kept or not entry.population:
                rejected["duplicate_or_no_population"] += 1
                continue
            kept[name] = {"population": entry.population, "zip_prefixes": prefixes}
        missing = [c for c in seed_cities if c not in kept]
        assert not missing, (state, missing)
        result["states"][state] = kept
        result["provenance"]["prompts"][state] = hashlib.sha256(prompt.encode()).hexdigest()

    for state, removals in REVIEW_REMOVALS["cities"].items():
        for name in removals:
            result["states"][state].pop(name, None)

    # Real ZIP codes per city, so addresses do not use ZIP codes that do not exist. A ZIP
    # code is kept only if it falls in the state's USPS range and no other city claims it.
    def draft_zips(state):
        names = sorted(result["states"][state])
        found = {}
        for start in range(0, len(names), 10):
            prompt = ZIPS.format(
                state=state, count=args.zips_per_city, cities=", ".join(names[start : start + 10])
            )
            for attempt in range(4):
                try:
                    drafted = model_cli.call(
                        prompt, StateZips, log, timeout=600, backend="gateway", cache_dir=cache
                    )
                    break
                except ValueError:
                    if attempt == 3:
                        raise
            result["provenance"]["prompts"][f"{state}:zips:{start}"] = hashlib.sha256(
                prompt.encode()
            ).hexdigest()
            for entry in drafted.cities:
                if entry.city in result["states"][state]:
                    found.setdefault(entry.city, set()).update(
                        z
                        for z in entry.zip_codes
                        if re.fullmatch(r"\d{5}", z) and prefix_in_state(z[:3], state)
                    )
        return state, found

    with ThreadPoolExecutor(8) as pool:
        drafted_zips = dict(pool.map(draft_zips, states))
    for state, found in drafted_zips.items():
        claims = Counter(z for zips in found.values() for z in zips)
        for city, entry in result["states"][state].items():
            removed = REVIEW_REMOVALS["zip_codes"].get(state, {})
            zips = sorted(z for z in found.get(city, ()) if claims[z] == 1 and z not in removed)
            rejected["zip_claimed_by_two_cities"] += len(found.get(city, ())) - len(zips)
            entry["zip_codes"] = zips

    seed_streets = sorted({a["address1"].split(" ", 1)[1] for a in addresses})
    suffix_counts = Counter(street_suffix(a["address1"].split(" ", 1)[1]) for a in addresses)
    suffixes = sorted(set(suffix_counts) - {""})
    seed_words = {s.rsplit(" ", 1)[0].casefold() for s in seed_streets}
    prompt = STREETS.format(sample=", ".join(seed_streets), count=args.streets)
    drafted = model_cli.call(
        prompt, model_cli.TextBatch, log, timeout=300, backend="gateway", cache_dir=cache
    )
    words, seen = [], set(seed_words)
    for value in drafted.values:
        value = value.strip()
        if not WORD.fullmatch(value) or " " in value:
            rejected["street_word_format"] += 1
        elif value.casefold() in seen:
            rejected["street_word_duplicate"] += 1
        elif value in REVIEW_REMOVALS["street_words"]:
            rejected["street_word_review"] += 1
        else:
            words.append(value)
            seen.add(value.casefold())
    # Each word gets a few suffixes, drawn with the seed's suffix shares, as a city may
    # have an Oak Street and an Oak Lane but rarely every combination.
    rng = random.Random(0)
    streets = list(seed_streets)
    for word in words:
        chosen = set()
        while len(chosen) < SUFFIXES_PER_WORD:
            chosen.add(rng.choices(suffixes, [suffix_counts[x] for x in suffixes])[0])
        streets += [f"{word} {suffix}" for suffix in sorted(chosen)]
    result["streets"] = streets
    result["review"] = REVIEW_REMOVALS
    result["provenance"].update(
        {
            "backend": "gateway",
            "model": os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash"),
            "drafted": date.today().isoformat(),
            "street_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "rejected": dict(rejected),
            "zip_ranges": {s: ZIP_RANGES[s] for s in states},
        }
    )
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(
        {
            "cities": {s: len(c) for s, c in result["states"].items()},
            "streets": len(streets),
            "rejected": dict(rejected),
        }
    )


if __name__ == "__main__":
    main()
