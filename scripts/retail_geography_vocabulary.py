"""Draft a larger retail address vocabulary with DeepSeek, for human review.

    .venv/bin/python scripts/retail_geography_vocabulary.py --reviewed

The tau2 retail seed puts 500 customers in 20 cities on 20 street names. A population of
tens of thousands drawn from those lists alone puts about a thousand customers on each
street name. DeepSeek drafts more cities in the seed's states, with populations and 3-digit
ZIP prefixes, the real ZIP codes of each city, and street names. The script keeps only
cities whose prefixes fall in the state's USPS range.

Each ZIP code is then classified, and only standard ZIP codes where people live are kept,
weighted by their residents, so no address uses a PO box only or single-organization ZIP
code. Each city gets its telephone area codes, checked against the state's own list and the
North American numbering plan, the length mix of its house numbers and its share of
addresses with an apartment or unit line, since both depend on how dense the city is. The
largest cities get lists of their own real streets, and other cities use common street
words with the US mix of street types, numbered streets and directionals.

Every prompt's reply is cached under runs/cache, so re-running the script only pays for new
prompts. ``--reviewed`` marks the output reviewed once ``REVIEW_REMOVALS`` reflects a review
of the draft. The reviewed file is committed, so builds read it and make no model calls.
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

# 2020 Census resident population in millions. Larger states get more cities, so the
# cities kept hold a similar share of each state's residents and customers outside the
# largest cities are spread over towns as real ones are.
STATE_POPULATION_MILLIONS = {
    "AZ": 7.15,
    "CA": 39.54,
    "CO": 5.77,
    "DC": 0.69,
    "FL": 21.54,
    "IL": 12.81,
    "IN": 6.79,
    "NC": 10.44,
    "NY": 20.20,
    "OH": 11.80,
    "PA": 13.00,
    "TX": 29.15,
    "WA": 7.71,
}
MAX_CITIES_PER_STATE = 160


class City(Model):
    city: str
    population: int = Field(ge=0)
    zip_prefixes: list[str]


class StateCities(Model):
    cities: list[City]


class Weighted(Model):
    value: str
    weight: float = Field(ge=0)


class WeightedBatch(Model):
    values: list[Weighted]


class ZipProfile(Model):
    zip: str
    kind: str
    residents: int = Field(ge=0)


class ZipProfiles(Model):
    values: list[ZipProfile]


class CityCodes(Model):
    city: str
    area_codes: list[str]


class StateCodes(Model):
    cities: list[CityCodes]


class CityAddresses(Model):
    city: str
    one_digit: float = Field(ge=0)
    two_digit: float = Field(ge=0)
    three_digit: float = Field(ge=0)
    four_digit: float = Field(ge=0)
    five_digit: float = Field(ge=0)
    largest_house_number: int = Field(ge=0)
    unit_share: float = Field(ge=0, le=100)


class StateAddresses(Model):
    cities: list[CityAddresses]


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

ZIP_PROFILE = """For each of these ZIP codes in {state} (state code), say what kind of ZIP
code it is and about how many people live in it.
kind is standard for a ZIP code that delivers to homes and businesses on streets, po_box for
one used only for post office boxes, unique for one assigned to a single organization,
building or agency, and military for a military ZIP code.
residents is the approximate number of residents of the ZIP code in the 2020 Census, 0 if
nobody lives there.
ZIP codes, each with the city it was listed for: {zips}.
Return JSON {{"values": [{{"zip": "78701", "kind": "standard", "residents": 12000}}]}}."""

CITY_AREA_CODES = """For each of these cities and towns in {state} (state code), list the
telephone area codes that serve it, including overlay codes, as three-digit strings.
Cities: {cities}.
Return JSON {{"cities": [{{"city": "...", "area_codes": ["512", "737"]}}]}}."""

STATE_AREA_CODES = """List every telephone area code in use in {state} (state code),
including overlay codes, as three-digit strings.
Return JSON {{"values": ["212"]}}."""

CITY_ADDRESSES = """For each of these cities and towns in {state} (state code), describe the
mailing addresses of its residents: the share in percent of house numbers with one, two,
three, four and five digits, the largest house number in residential use in the city, and
the share in percent of residential addresses that have an apartment, unit or suite line,
that is homes in buildings with two or more units. House numbers written with a hyphen,
such as 123-45 in Queens, count by their digits before the hyphen.
Cities: {cities}.
Return JSON {{"cities": [{{"city": "...", "one_digit": 2, "two_digit": 10,
"three_digit": 35, "four_digit": 45, "five_digit": 8, "largest_house_number": 14000,
"unit_share": 30}}]}}."""

CITY_STREETS = """List {count} different real residential streets in {city}, {state} (state
code), spread across its neighborhoods, each as it is written in a mailing address: with the
full street type word, such as Street, Avenue, Boulevard, Drive, Road, Lane, Court, Place,
Way or Terrace, and any directional the address needs, such as West Fullerton Avenue in
Chicago or Connecticut Avenue NW in Washington, DC. Plain ASCII; only streets that exist;
no highways or expressways.
Return JSON {{"values": ["West Fullerton Avenue"]}}."""

STREET_TYPES = """For residential street addresses across the US, give the approximate share
in percent of street names by their street type word, written in full: Street, Avenue,
Drive, Road, Lane, Court, Way, Boulevard, Place, Circle, Terrace, Parkway, Trail and any
other common type. Shares sum to 100.
Return JSON {{"values": [{{"value": "Street", "weight": 20}}]}}."""

STREET_SHAPES = """For residential street addresses across the US, give the approximate share
in percent of addresses whose street name is a numbered street, such as 2nd Avenue or 14th
Street (value numbered), and of addresses whose street name begins with a directional word,
such as North Main Street or West 3rd Street (value directional).
Return JSON {{"values": [{{"value": "numbered", "weight": 10}}]}}."""

SUFFIXES_PER_WORD = 2
# Street type words accepted in drafted street names, written in full as the seed does.
STREET_TYPES_ALLOWED = tuple(
    re.findall(
        r"\w+",
        "Street Avenue Drive Road Lane Court Way Boulevard Place Circle Terrace Parkway Trail "
        "Loop Path Square Pike Row Run Walk Crossing Point Ridge Plaza",
    )
)
DIRECTIONS = ("North", "South", "East", "West")
QUADRANTS = ("NW", "NE", "SW", "SE")
STREET_WORD = (
    r"(?:[A-Z][a-z]+|(?:Mc|Mac)[A-Z][a-z]+|[A-Z][a-z]*'[A-Z]?[a-z]+|[A-Z]\.?|(?:St|Mt|Ft)\."
    r"|\d{1,3}(?:st|nd|rd|th)"
    r"|Jr\.?|de|la|del|of|the)"
)
STREET_NAME = re.compile(
    r"(?:(?:North|South|East|West|Northeast|Northwest|Southeast|Southwest) )?"
    rf"{STREET_WORD}(?: {STREET_WORD}){{0,4}}"
    r"(?: (?:NW|NE|SW|SE|North|South|East|West))?\Z"
)
# Area codes: NXX with N 2 to 9, the middle digit 9 reserved for expansion, and no N11
# service codes, 555 or reserved 37X and 96X codes.
AREA_CODE = re.compile(r"[2-9][0-8]\d\Z")
LARGE_CITY = 300_000
MIN_ZIP_RESIDENTS = 500

ZIP_KINDS = ("standard", "po_box", "unique", "military")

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
        "TX": {
            "78710": "Austin PO box ZIP code; 78708 to 78720 are PO box and unique ZIP codes",
        },
        "WA": {
            "98174": "Unique ZIP code of the Henry M. Jackson Federal Building in Seattle",
        },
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
    "area_codes": {},
    "city_streets": {},
}

# Reviewed corrections to drafted values: state, then city, then the corrected fields and
# the reason, as a pair.
REVIEW_OVERRIDES = {
    "city_addresses": {
        "NY": {
            "New York": (
                {
                    "house_number_digits": {"1": 0.03, "2": 0.17, "3": 0.42, "4": 0.38},
                    "house_number_max": 9999,
                    "unit_share": 0.8,
                },
                (
                    "New York City house numbers stop at four digits, and Queens numbers such as "
                    "123-45 have at most three digits before the hyphen; about four in five homes "
                    "are in buildings with two or more units, so most addresses have a unit line"
                ),
            ),
        },
        "DC": {
            "Washington": (
                {"unit_share": 0.55},
                "Over half of Washington, DC homes are in buildings with two or more units",
            ),
        },
    },
}


def prefix_in_state(prefix, state):
    return bool(re.fullmatch(r"\d{3}", prefix)) and any(
        low <= int(prefix) <= high for low, high in ZIP_RANGES[state]
    )


def street_suffix(street):
    return street.rsplit(" ", 1)[-1] if " " in street else ""


def area_code(code):
    code = code.strip()
    return (
        AREA_CODE.fullmatch(code) is not None
        and code[1:] != "11"
        and code != "555"
        and code[:2] not in {"37", "96"}
    )


def street_type(street):
    """The street type word, ignoring a trailing directional or DC quadrant."""
    words = street.split()
    if words and words[-1] in QUADRANTS + DIRECTIONS and len(words) > 2:
        words = words[:-1]
    return words[-1] if words else ""


def valid_street(street):
    return re.fullmatch(r"(?:(?:North|South|East|West) )?Broadway", street) is not None or (
        STREET_NAME.fullmatch(street) is not None
        and street_type(street) in STREET_TYPES_ALLOWED
        and len(street.split()) >= 2
    )


def ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def call(prompt, schema, log, cache, attempts=4, required=True):
    """A malformed reply is retried; with ``required=False`` a prompt that never gets a
    valid reply returns None, so its entries are asked again in smaller batches."""
    for attempt in range(attempts):
        try:
            return model_cli.call(
                prompt, schema, log, timeout=600, backend="gateway", cache_dir=cache
            )
        except ValueError:
            if attempt == attempts - 1:
                if required:
                    raise
                return None


def percent_shares(values):
    total = sum(values.values())
    return {k: round(v / total, 4) for k, v in values.items() if v > 0} if total else {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities-per-state", type=int, default=40, help="at least")
    parser.add_argument("--cities-per-million", type=float, default=4)
    parser.add_argument("--streets", type=int, default=200)
    parser.add_argument("--zips-per-city", type=int, default=40)
    parser.add_argument("--city-streets", type=int, default=80)
    parser.add_argument("--reviewed", action="store_true")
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
    result = {"version": 2, "reviewed": args.reviewed, "states": {}, "provenance": {"prompts": {}}}
    rejected = Counter()
    for state in states:
        seed_cities = sorted(city for s, city in seed_prefixes if s == state)
        count = min(
            MAX_CITIES_PER_STATE,
            max(
                args.cities_per_state,
                round(args.cities_per_million * STATE_POPULATION_MILLIONS[state]),
            ),
        )
        prompt = CITIES.format(count=count, state=state, seed_cities=", ".join(seed_cities))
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

    pool = ThreadPoolExecutor(8)
    prompts = result["provenance"]["prompts"]

    # Keep standard ZIP codes where people live, weighted by residents. Codes the model
    # skips are asked again in smaller batches, and dropped if it never answers.
    def profile_zips(state, listed, label="zip_profiles"):
        found, pending = {}, listed
        for attempt in range(3):
            size = max(10, 60 // 2**attempt)
            for start in range(0, len(pending), size):
                batch = pending[start : start + size]
                prompt = ZIP_PROFILE.format(
                    state=state, zips=", ".join(f"{z} ({c})" for z, c in batch)
                )
                prompts[f"{state}:{label}:{attempt}:{start}"] = hashlib.sha256(
                    prompt.encode()
                ).hexdigest()
                wanted = {z for z, _ in batch}
                reply = call(prompt, ZipProfiles, log, cache, required=False)
                for entry in reply.values if reply else ():
                    if entry.zip in wanted:
                        found[entry.zip] = entry
            pending = [(z, c) for z, c in pending if z not in found]
            if not pending:
                break
        return found, pending

    zip_removed = Counter()

    def residential(state, zips, found):
        removals = REVIEW_REMOVALS["zip_codes"].get(state, {})
        residents = {}
        for z in zips:
            profile = found.get(z)
            if profile is None:
                zip_removed["no_answer"] += 1
            elif profile.kind != "standard":
                zip_removed[profile.kind if profile.kind in ZIP_KINDS else "other"] += 1
            elif profile.residents < MIN_ZIP_RESIDENTS:
                zip_removed["few_residents"] += 1
            elif z in removals:
                zip_removed["review"] += 1
            else:
                residents[z] = profile.residents
        return residents

    def state_zips(state):
        cities = result["states"][state]
        listed = [(z, c) for c, e in cities.items() for z in e["zip_codes"]]
        found, _ = profile_zips(state, listed)
        kept = {c: residential(state, e["zip_codes"], found) for c, e in cities.items()}
        # A city whose drafted ZIP codes all turn out to be PO box or shared ones is asked
        # about on its own, and keeps new residential ZIP codes no other city has.
        taken = {z for e in cities.values() for z in e["zip_codes"]}
        retry = {}
        for city in sorted(c for c, zips in kept.items() if not zips):
            prompt = ZIPS.format(state=state, count=args.zips_per_city, cities=city)
            prompts[f"{state}:{city}:zips"] = hashlib.sha256(prompt.encode()).hexdigest()
            drafted_city = call(prompt, StateZips, log, cache)
            retry[city] = sorted(
                {
                    z
                    for entry in drafted_city.cities
                    if entry.city == city
                    for z in entry.zip_codes
                    if re.fullmatch(r"\d{5}", z)
                    and prefix_in_state(z[:3], state)
                    and z not in taken
                }
            )
            taken.update(retry[city])
        if retry:
            listed = [(z, c) for c, zips in retry.items() for z in zips]
            found, _ = profile_zips(state, listed, "zip_profiles_retry")
            for city, zips in retry.items():
                kept[city] = residential(state, zips, found)
        return state, kept

    for state, kept in pool.map(state_zips, states):
        for city, residents in kept.items():
            entry = result["states"][state][city]
            entry["zip_codes"] = sorted(residents)
            entry["zip_residents"] = dict(sorted(residents.items()))
            if not residents:
                assert (state, city) not in seed_prefixes, (state, city)
                del result["states"][state][city]
                zip_removed["cities_left_without_zip_codes"] += 1
    rejected.update({f"zip_{k}": v for k, v in zip_removed.items()})

    # Telephone area codes: a city keeps a code only if the state's own list has it, it is
    # a valid geographic code, and no other state claims it.
    def draft_codes(state):
        names = sorted(result["states"][state])
        state_prompt = STATE_AREA_CODES.format(state=state)
        prompts[f"{state}:area_codes"] = hashlib.sha256(state_prompt.encode()).hexdigest()
        state_codes = {
            c.strip() for c in call(state_prompt, model_cli.TextBatch, log, cache).values
        }
        found = {}
        for start in range(0, len(names), 15):
            prompt = CITY_AREA_CODES.format(
                state=state, cities=", ".join(names[start : start + 15])
            )
            prompts[f"{state}:city_area_codes:{start}"] = hashlib.sha256(
                prompt.encode()
            ).hexdigest()
            for entry in call(prompt, StateCodes, log, cache).cities:
                if entry.city in result["states"][state]:
                    found.setdefault(entry.city, set()).update(c.strip() for c in entry.area_codes)
        return state, {c for c in state_codes if area_code(c)}, found

    drafted_codes = {state: (codes, found) for state, codes, found in pool.map(draft_codes, states)}
    claims = Counter(c for codes, _ in drafted_codes.values() for c in codes)
    for state, (codes, found) in drafted_codes.items():
        removed = REVIEW_REMOVALS["area_codes"].get(state, {})
        for city, entry in list(result["states"][state].items()):
            kept = sorted(
                c
                for c in found.get(city, ())
                if area_code(c) and c in codes and claims[c] == 1 and c not in removed
            )
            rejected["area_codes_removed"] += len(found.get(city, ())) - len(kept)
            if not kept:
                assert (state, city) not in seed_prefixes, (state, city)
                del result["states"][state][city]
                rejected["cities_left_without_area_codes"] += 1
            else:
                entry["area_codes"] = kept

    # House number lengths and the share of addresses with a unit line, per city.
    def usable(entry):
        return (
            entry.one_digit + entry.two_digit + entry.three_digit + entry.four_digit > 0
            and 0 < entry.unit_share < 100
            and entry.largest_house_number >= 10
        )

    # Cities the model skips or answers with zeros are asked again in smaller batches.
    def draft_addresses(state):
        found, pending = {}, sorted(result["states"][state])
        for attempt, size in enumerate((20, 6, 2)):
            for start in range(0, len(pending), size):
                prompt = CITY_ADDRESSES.format(
                    state=state, cities=", ".join(pending[start : start + size])
                )
                prompts[f"{state}:addresses:{attempt}:{start}"] = hashlib.sha256(
                    prompt.encode()
                ).hexdigest()
                reply = call(prompt, StateAddresses, log, cache, required=False)
                for entry in reply.cities if reply else ():
                    if entry.city in pending and usable(entry):
                        found[entry.city] = entry
            pending = [c for c in pending if c not in found]
            if not pending:
                break
        return state, found

    digit_keys = ("one_digit", "two_digit", "three_digit", "four_digit", "five_digit")
    for state, found in pool.map(draft_addresses, states):
        for city, entry in result["states"][state].items():
            drafted_city = found.get(city)
            if drafted_city is None:
                # Cities without a usable profile fall back to the national mix.
                rejected["city_addresses_missing"] += 1
                continue
            # House number lengths beyond the city's largest house number are left out.
            largest = drafted_city.largest_house_number
            digits = percent_shares(
                {
                    str(i + 1): getattr(drafted_city, key)
                    for i, key in enumerate(digit_keys)
                    if 10**i <= largest
                }
            )
            fields = {
                "house_number_digits": digits,
                "house_number_max": largest,
                "unit_share": drafted_city.unit_share / 100,
            }
            override = REVIEW_OVERRIDES["city_addresses"].get(state, {}).get(city)
            if override:
                fields.update(override[0])
            entry["house_number_digits"] = fields["house_number_digits"]
            entry["house_number_max"] = fields["house_number_max"]
            entry["unit_share"] = round(fields["unit_share"], 3)

    # Real streets of the largest cities.
    large = [
        (state, city)
        for state in states
        for city, entry in result["states"][state].items()
        if entry["population"] >= LARGE_CITY
    ]

    def draft_streets(place):
        state, city = place
        prompt = CITY_STREETS.format(count=args.city_streets, city=city, state=state)
        prompts[f"{state}:{city}:streets"] = hashlib.sha256(prompt.encode()).hexdigest()
        return place, call(prompt, model_cli.TextBatch, log, cache).values

    for (state, city), drafted_streets in pool.map(draft_streets, large):
        removed = REVIEW_REMOVALS["city_streets"].get(f"{state}:{city}", {})
        kept = []
        for street in drafted_streets:
            street = " ".join(street.split())
            if valid_street(street) and street not in removed and street not in kept:
                kept.append(street)
            else:
                rejected["city_street_removed"] += 1
        result["states"][state][city]["streets"] = kept

    # Common street words with the US mix of street types, numbered streets and
    # directionals, for every other city.
    seed_streets = sorted({a["address1"].split(" ", 1)[1] for a in addresses})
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
    types_prompt, shapes_prompt = STREET_TYPES.format(), STREET_SHAPES.format()
    types = {
        e.value.strip(): e.weight
        for e in call(types_prompt, WeightedBatch, log, cache).values
        if e.value.strip() in STREET_TYPES_ALLOWED and e.weight > 0
    }
    types = percent_shares(types)
    shapes = {
        e.value: e.weight / 100 for e in call(shapes_prompt, WeightedBatch, log, cache).values
    }
    assert {"numbered", "directional"} <= set(shapes) and all(
        0 < shapes[k] < 0.5 for k in ("numbered", "directional")
    ), shapes
    # Each word gets a few street types, drawn with the US shares, as a city may have an Oak
    # Street and an Oak Lane but rarely every combination.
    rng = random.Random(0)
    type_names = sorted(types)
    streets = list(seed_streets)
    for word in sorted({s.rsplit(" ", 1)[0] for s in seed_streets} - {"Broadway"}) + words:
        chosen = {street_suffix(s) for s in seed_streets if s.rsplit(" ", 1)[0] == word}
        while len(chosen) < SUFFIXES_PER_WORD:
            chosen.add(rng.choices(type_names, [types[x] for x in type_names])[0])
        streets += [f"{word} {suffix}" for suffix in sorted(chosen)]
    streets = sorted(set(streets), key=streets.index)
    result["streets"] = streets
    result["street_mix"] = {
        "types": types,
        "numbered_share": round(shapes["numbered"], 4),
        "directional_share": round(shapes["directional"], 4),
        "numbered_types": {"Street": 0.6, "Avenue": 0.4},
        "directions": list(DIRECTIONS),
        "note": "Numbered streets run from 1st to 100th, each number weighted by one over the number, as low numbers are far more common.",
    }
    result["review"] = REVIEW_REMOVALS
    result["review_overrides"] = REVIEW_OVERRIDES
    result["provenance"].update(
        {
            "backend": "gateway",
            "model": os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash"),
            "drafted": date.today().isoformat(),
            "street_prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "street_mix_prompt_sha256": [
                hashlib.sha256(p.encode()).hexdigest() for p in (types_prompt, shapes_prompt)
            ],
            "rejected": dict(rejected),
            "zip_ranges": {s: ZIP_RANGES[s] for s in states},
            "zip_rules": f"Standard ZIP codes with at least {MIN_ZIP_RESIDENTS} residents, weighted by residents.",
            "area_code_rules": "Valid NXX geographic codes (no N9X, N11, 555, 37X or 96X), in the state's own drafted list and claimed by no other state.",
        }
    )
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(
        {
            "cities": {s: len(c) for s, c in result["states"].items()},
            "zip_codes": sum(
                len(e["zip_codes"]) for c in result["states"].values() for e in c.values()
            ),
            "streets": len(streets),
            "city_streets": {
                f"{s}:{c}": len(result["states"][s][c].get("streets", [])) for s, c in large
            },
            "rejected": dict(rejected),
        }
    )


if __name__ == "__main__":
    main()
