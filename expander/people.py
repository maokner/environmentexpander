"""Realistic people for any table: one identity per row, shared by its person fields.

Names, emails and address lines come from the reviewed identity vocabulary, and cities,
ZIP codes, area codes and streets from the reviewed geography vocabulary, so nothing
drafted by a model is executed. Formats follow the seed: a seed that writes phones as
``(312) 555-0100`` or states as ``Illinois`` gets new values written the same way.
"""

import re
from collections import Counter

from .places import US_STATES, is_us_country
from .seed_profile import parse_temporal

DEFAULT_PHONE = "(DDD) DDD-DDDD"
# Ages of adult account holders, by decade of birth year offset from 2026.
AGE_BANDS = ((18, 29, 19), (30, 39, 19), (40, 49, 17), (50, 59, 17), (60, 69, 15), (70, 89, 13))


def phone_template(value):
    """The seed phone's layout with each digit replaced by D, if it is a US number."""
    if not isinstance(value, str):
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10 or (len(digits) == 11 and digits[0] == "1"):
        template = re.sub(r"\d", "D", value)
        return template if len(digits) == 10 else template.replace("D", "1", 1)
    return None


class PersonFactory:
    """One realistic US person per generated row.

    ``roles`` maps each person field to its role. ``seed_values`` maps each field to its
    existing values (seed and earlier generated rows), which set formats and keep names and
    emails unique.
    """

    def __init__(self, roles, seed_values, identity_vocabulary, geography_vocabulary):
        from .retail_identity import RealisticIdentities

        self.roles = roles
        # Optional person fields stay missing as often as in the seed.
        self.null_share = {
            field: values.count(None) / len(values)
            for field, values in seed_values.items()
            if values and None in values
        }
        by_role = {}
        for field, role in roles.items():
            by_role.setdefault(role, []).extend(seed_values.get(field, []))
        self.by_role = by_role
        firsts, lasts = by_role.get("first_name", []), by_role.get("last_name", [])
        existing = []
        if firsts and lasts and len(firsts) == len(lasts):
            existing = [
                {"name": {"first_name": f, "last_name": last}, "email": ""}
                for f, last in zip(firsts, lasts, strict=True)
                if isinstance(f, str) and isinstance(last, str)
            ]
        for full in by_role.get("full_name", []):
            if isinstance(full, str) and " " in full.strip():
                first, _, last = full.strip().rpartition(" ")
                existing.append({"name": {"first_name": first, "last_name": last}, "email": ""})
        self.identities = RealisticIdentities(identity_vocabulary, existing)
        self.identities.emails |= {
            e.casefold() for e in by_role.get("email", []) if isinstance(e, str)
        }
        templates = Counter(
            t for t in map(phone_template, by_role.get("phone", [])) if t is not None
        )
        if not templates:
            templates = Counter({DEFAULT_PHONE: 1})
        self.phone_templates = list(templates)
        self.phone_weights = [templates[t] for t in self.phone_templates]
        states = [s for s in by_role.get("state", []) if isinstance(s, str)]
        self.state_names = bool(states) and sum(len(s.strip()) > 2 for s in states) * 2 > len(
            states
        )
        countries = Counter(c for c in by_role.get("country", []) if is_us_country(c))
        self.country = countries.most_common(1)[0][0] if countries else "USA"
        zips = [z for z in by_role.get("zip", []) if isinstance(z, str)]
        self.zip_plus_four = bool(zips) and sum(len(z) == 10 for z in zips) * 2 > len(zips)
        address2 = by_role.get("address2", [])
        self.empty_unit = None if address2 and "" not in address2 else ""
        self.birth_dates = [b for b in by_role.get("birth_date", []) if parse_temporal(b)]
        self.places, self.place_weights = [], []
        for state, cities in geography_vocabulary["states"].items():
            for city, entry in cities.items():
                zip_codes = entry.get("zip_codes") or []
                if zip_codes:
                    self.places.append((state, city, entry))
                    self.place_weights.append(entry["population"])
        if not self.places:
            raise ValueError("The geography vocabulary lists no cities with ZIP codes")
        self.streets = list(geography_vocabulary["streets"])
        self.addresses = set()

    def person(self, rng):
        name = self.identities.name(rng)
        state, city, entry = rng.choices(self.places, self.place_weights)[0]
        values = {
            "first_name": name["first_name"],
            "last_name": name["last_name"],
            "full_name": f"{name['first_name']} {name['last_name']}",
            "email": self.identities.email(name, rng).lower(),
            "phone": self.phone(entry, rng),
            "city": city,
            "state": US_STATES.get(state, state) if self.state_names else state,
            "zip": self.zip_code(entry, rng),
            "country": self.country,
            "birth_date": self.birth_date(name, rng),
        }
        for _ in range(1000):
            line1 = f"{self.identities.house_number(rng)} {rng.choice(self.streets)}"
            line2 = self.identities.address2(rng) or self.empty_unit
            key = (line1, line2, city, values["zip"])
            if key not in self.addresses:
                self.addresses.add(key)
                break
        else:
            raise ValueError("Cannot allocate a new address within the retry budget")
        values["address1"] = line1
        values["address2"] = line2
        values["street_address"] = f"{line1} {line2}" if line2 else line1
        return values

    def phone(self, entry, rng):
        codes = entry.get("area_codes") or []
        area = rng.choice(codes) if codes else None
        while area is None or area[1:] == "11" or area == "555":
            area = f"{rng.randint(2, 9)}{rng.randint(0, 8)}{rng.randint(0, 9)}"
        exchange = None
        while exchange is None or exchange[1:] == "11" or exchange == "555":
            exchange = f"{rng.randint(2, 9)}{rng.randint(0, 9)}{rng.randint(0, 9)}"
        digits = iter(area + exchange + f"{rng.randrange(10000):04d}")
        template = rng.choices(self.phone_templates, self.phone_weights)[0]
        return "".join(next(digits) if ch == "D" else ch for ch in template)

    def zip_code(self, entry, rng):
        codes = entry["zip_codes"]
        if isinstance(codes, dict):
            code = rng.choices(list(codes), list(codes.values()))[0]
        else:
            code = rng.choice(codes)
        return f"{code}-{rng.randrange(10000):04d}" if self.zip_plus_four else code

    def birth_date(self, name, rng):
        year = name.get("birth_year")
        if year is None:
            low, high, _ = rng.choices(AGE_BANDS, [w for *_, w in AGE_BANDS])[0]
            year = 2026 - rng.randint(low, high)
        month = rng.randint(1, 12)
        day = rng.randint(1, 28 if month == 2 else 30 if month in (4, 6, 9, 11) else 31)
        value = f"{year:04d}-{month:02d}-{day:02d}"
        if self.birth_dates:
            value += rng.choice(self.birth_dates)[10:]
        return value
