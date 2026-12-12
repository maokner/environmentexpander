"""Seeded email variation and auditable classification from actual customer records."""

import itertools
import math
import re
import unicodedata

DOMAINS = ("gmail.com", "outlook.com", "yahoo.com", "icloud.com", "proton.me", "fastmail.com")
FORMATS = (
    "first.last",
    "first_last",
    "firstlast",
    "initial.last",
    "first.initial",
    "initials",
    "last.first",
    "first",
)


def email_parts(name):
    def clean(value):
        value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
        return re.sub(r"[^a-z]", "", value.lower())

    first, last = (clean(name.get(key, "")) for key in ("first_name", "last_name"))
    if not first or not last:
        raise ValueError("Customer names must contain letters for email generation")
    return {
        "first.last": f"{first}.{last}",
        "first_last": f"{first}_{last}",
        "firstlast": first + last,
        "initial.last": f"{first[0]}.{last}",
        "first.initial": f"{first}.{last[0]}",
        "initials": first[0] + last[0],
        "last.first": f"{last}.{first}",
        "first": first,
    }


def classify_email(user):
    """Classify values rather than trusting generator labels; unknown formats stay other."""
    email = user.get("email", "")
    if not isinstance(email, str) or not re.fullmatch(
        r"[a-zA-Z0-9._+-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", email
    ):
        return {"domain": "invalid", "format": "invalid", "numeric_suffix": False}
    local, domain = email.lower().split("@")
    numeric = bool(re.search(r"\d+$", local))
    stem = re.sub(r"[._]?\d+$", "", local)
    try:
        matches = [key for key, value in email_parts(user.get("name", {})).items() if value == stem]
    except ValueError:
        matches = []
    return {
        "domain": domain,
        "format": matches[0] if matches else "other",
        "numeric_suffix": numeric,
    }


def varied_email(name, domain, style, used, rng):
    """Choose optional random suffixes; never embed the user ID or row index."""
    base = email_parts(name)[style]
    for attempt in range(1000):
        suffix = str(rng.randint(10, 9999)) if attempt or rng.random() < 0.35 else ""
        email = f"{base}{suffix}@{domain}"
        if email not in used:
            used.add(email)
            return email
    raise ValueError("Cannot allocate a unique email within the retry budget")


EMAIL_TOKEN = re.compile(r"\{(first|last|f|l|nick|word|yy|yyyy|n)\}")
UNIT_TOKEN = re.compile(r"\{(n|L)\}")
PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net", "test.com")
# Email birth years and the birth decades of the vocabulary: born 1940 to 2006.
FIRST_BIRTH_YEAR, LAST_BIRTH_YEAR = 1940, 2006
UNIT_LETTERS = "ABCDEF"


def letters(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", value.lower())


def decade_years(decade):
    """Birth years of a vocabulary decade such as "1980s", within the vocabulary's range."""
    start = int(decade[:4])
    return max(start, FIRST_BIRTH_YEAR), min(start + 9, LAST_BIRTH_YEAR)


class Table:
    """Values with precomputed cumulative weights, for fast repeated weighted draws."""

    def __init__(self, weights):
        items = [(k, w) for k, w in weights.items() if w > 0]
        if not items:
            raise ValueError("A weighted table needs at least one positive weight")
        self.values = [k for k, _ in items]
        self.cumulative = list(itertools.accumulate(w for _, w in items))
        self.total = self.cumulative[-1]
        self.shares = {k: w / self.total for k, w in items}

    def draw(self, rng):
        return rng.choices(self.values, cum_weights=self.cumulative)[0]


class RealisticIdentities:
    """Names, emails and address lines like a real US retailer's customers.

    Values come from a reviewed vocabulary: frequency-weighted first and last names, email
    providers and local-part formats with their shares, second address line forms and house
    number lengths. Emails are unique across the seed and every generated customer, and
    full names are unique too unless ``unique_names`` is false. No generated full name
    repeats a seed customer's. Email formats are templates over a fixed set of tokens, so
    nothing drafted by a model is executed.

    A version 2 vocabulary also says where names come from. A customer gets a heritage
    group and a birth decade by their shares, then a first name in proportion to how many
    people of that group and decade have it, and a surname in proportion to how many people
    of that group have it, so names go together as real ones do. The email birth year falls
    in the customer's birth decade. Regional internet providers are weighted by the
    customer's state, some emails use a nickname or a handle word instead of the name, and
    house numbers, unit lines and unit numbers follow the city and the unit form.
    """

    def __init__(self, vocabulary, existing_users=(), *, unique_names=True):
        if not vocabulary.get("reviewed"):
            raise ValueError("Review the identity vocabulary before generating with it")
        self.vocabulary = vocabulary
        self.unique_names = unique_names
        self.first, self.first_weights = zip(*vocabulary["first_names"].items())
        self.last, self.last_weights = zip(*vocabulary["last_names"].items())
        self.first_table = Table(vocabulary["first_names"])
        self.last_table = Table(vocabulary["last_names"])
        self.domains, self.domain_weights = zip(*vocabulary["email_domains"].items())
        self.patterns, self.pattern_weights = zip(*vocabulary["email_patterns"].items())
        self.units, self.unit_weights = zip(*vocabulary["address2_forms"].items())
        self.digits, self.digit_weights = zip(*vocabulary["house_number_digits"].items())
        for pattern in self.patterns:
            if EMAIL_TOKEN.sub("", pattern).strip("._") or not EMAIL_TOKEN.search(pattern):
                raise ValueError(f"Unsupported email pattern {pattern!r}")
        handles = vocabulary.get("email_handles", ())
        # Handle words with shares, or an unweighted list in older vocabularies.
        self.handles = (
            Table(handles if isinstance(handles, dict) else dict.fromkeys(handles, 1))
            if handles
            else None
        )
        self.nicknames = vocabulary.get("nicknames", {})
        self.regions = vocabulary.get("email_domain_regions", {})
        self.unit_numbers = vocabulary.get("unit_numbers", {})
        for pattern in self.patterns:
            if "{word}" in pattern and not self.handles:
                raise ValueError(f"Email pattern {pattern!r} needs reviewed handle words")
        self.profiled = "first_name_profiles" in vocabulary and "last_name_groups" in vocabulary
        if self.profiled:
            self._fit_profiles(vocabulary)
        self._domain_tables, self._pattern_tables = {}, {}
        self.seed_names = {
            (letters(u["name"]["first_name"]), letters(u["name"]["last_name"]))
            for u in existing_users
        }
        self.names = set(self.seed_names)
        self.emails = {u["email"].casefold() for u in existing_users}

    def _fit_profiles(self, vocabulary):
        firsts = vocabulary["first_name_profiles"]
        lasts = vocabulary["last_name_groups"]
        self.group_table = Table(vocabulary["groups"])
        self.decade_table = Table(vocabulary["birth_decades"])
        self.first_tables, self.last_tables = {}, {}
        for group in self.group_table.values:
            self.last_tables[group] = Table(
                {
                    name: weight * lasts[name][group]
                    for name, weight in vocabulary["last_names"].items()
                    if name in lasts
                }
            )
            for decade in self.decade_table.values:
                self.first_tables[(group, decade)] = Table(
                    {
                        name: weight
                        * firsts[name]["groups"][group]
                        * firsts[name]["decades"][decade]
                        for name, weight in vocabulary["first_names"].items()
                        if name in firsts
                    }
                )

    def draw_name(self, rng):
        """One full name and birth year from the vocabulary, with no uniqueness rules."""
        if not self.profiled:
            return {
                "first_name": self.first_table.draw(rng),
                "last_name": self.last_table.draw(rng),
                "birth_year": rng.randint(1945, LAST_BIRTH_YEAR),
            }
        group, decade = self.group_table.draw(rng), self.decade_table.draw(rng)
        return {
            "first_name": self.first_tables[(group, decade)].draw(rng),
            "last_name": self.last_tables[group].draw(rng),
            "birth_year": rng.randint(*decade_years(decade)),
        }

    def name(self, rng):
        """A full name with ``birth_year``; never a seed customer's full name."""
        for _ in range(10000):
            name = self.draw_name(rng)
            key = (letters(name["first_name"]), letters(name["last_name"]))
            if key in self.seed_names or (self.unique_names and key in self.names):
                continue
            self.names.add(key)
            return name
        raise ValueError("The identity vocabulary cannot supply another unique full name")

    def domain_shares(self, state=None):
        """Email provider shares for a customer in ``state``.

        A regional internet provider's share is spread over the states it serves, so its
        national share stays the reviewed one, and it is never used elsewhere.
        """
        if state not in self._domain_tables:
            weights = {}
            for domain, share in zip(self.domains, self.domain_weights):
                region = self.regions.get(domain)
                if region is None:
                    weights[domain] = share
                elif state is None:
                    weights[domain] = 0
                elif state in region["states"]:
                    weights[domain] = share / max(region["footprint_share"], 0.01)
            self._domain_tables[state] = Table(weights)
        return self._domain_tables[state]

    def applicable(self, pattern, name):
        if "{nick}" in pattern and not self.nicknames.get(name["first_name"]):
            return False
        return "{word}" not in pattern or bool(self.handles)

    def pattern_shares(self, name):
        """Email format shares for this name: formats it cannot fill are left out."""
        key = bool(self.nicknames.get(name["first_name"]))
        if key not in self._pattern_tables:
            self._pattern_tables[key] = Table(
                {
                    p: w
                    for p, w in zip(self.patterns, self.pattern_weights)
                    if self.applicable(p, name)
                }
            )
        return self._pattern_tables[key]

    def email(self, name, rng, *, state=None):
        first, last = letters(name["first_name"]), letters(name["last_name"])
        year = name.get("birth_year") or rng.randint(1945, LAST_BIRTH_YEAR)
        nicknames = self.nicknames.get(name["first_name"], ())
        patterns = self.pattern_shares(name)
        domains = self.domain_shares(state)
        for _ in range(1000):
            values = {
                "first": first,
                "last": last,
                "f": first[0],
                "l": last[0],
                "nick": rng.choice(nicknames) if nicknames else first,
                "yy": f"{year % 100:02d}",
                "yyyy": str(year),
            }
            pattern = patterns.draw(rng)
            local = EMAIL_TOKEN.sub(
                lambda m, v=values: (
                    str(rng.randint(1, 10 ** rng.randint(1, 3) - 1))
                    if m.group(1) == "n"
                    else self.handles.draw(rng)
                    if m.group(1) == "word"
                    else v[m.group(1)]
                ),
                pattern,
            )
            email = f"{local}@{domains.draw(rng)}"
            if email.casefold() not in self.emails:
                self.emails.add(email.casefold())
                return email
        raise ValueError("Cannot allocate a unique email within the retry budget")

    def house_number(self, rng, *, digits=None, maximum=None):
        """A house number. ``digits`` gives the city's shares of number lengths and
        ``maximum`` its largest house number."""
        for _ in range(100):
            if digits:
                length = int(Table(digits).draw(rng)) if isinstance(digits, dict) else int(digits)
            else:
                length = int(rng.choices(self.digits, self.digit_weights)[0])
            low, high = 1 if length == 1 else 10 ** (length - 1), 10**length - 1
            if maximum:
                high = min(high, maximum)
            if low <= high:
                return str(rng.randint(low, high))
        raise ValueError("No house number fits the city's reviewed lengths and maximum")

    def unit_number(self, form, rng):
        spec = self.unit_numbers.get(form)
        if spec is None:
            # Unit numbers: mostly one to three digits.
            return rng.randint(1, 10 ** rng.choices((1, 2, 3, 4), (25, 35, 30, 10))[0] - 1)
        for _ in range(100):
            length = int(Table(spec["digits"]).draw(rng))
            low, high = 10 ** (length - 1), min(10**length - 1, spec["maximum"])
            if low <= high:
                return rng.randint(low, high)
        raise ValueError(f"No unit number fits the reviewed range for {form!r}")

    def address2(self, rng, *, unit_share=None):
        """A second address line; ``unit_share`` is the city's share of addresses with one."""
        if unit_share is None:
            form = rng.choices(self.units, self.unit_weights)[0]
        elif rng.random() >= unit_share:
            form = "none"
        else:
            form = rng.choices(
                [u for u in self.units if u != "none"],
                [w for u, w in zip(self.units, self.unit_weights) if u != "none"],
            )[0]
        if form == "none":
            return ""
        return UNIT_TOKEN.sub(
            lambda m: (
                str(self.unit_number(form, rng)) if m.group(1) == "n" else rng.choice(UNIT_LETTERS)
            ),
            form,
        )

    def collision_moments(self):
        """Sums of squared and cubed full-name probabilities, ``(S2, S3)``.

        Among ``N`` independent draws the number of pairs sharing a full name has mean
        ``N(N-1)/2 * S2``; ``S3`` gives its variance.
        """
        if not self.profiled:
            first, last = self.first_table.shares, self.last_table.shares
            return (
                sum(p**2 for p in first.values()) * sum(p**2 for p in last.values()),
                sum(p**3 for p in first.values()) * sum(p**3 for p in last.values()),
            )
        groups = self.group_table.shares
        first = {
            g: {
                name: sum(
                    d_share * self.first_tables[(g, d)].shares.get(name, 0)
                    for d, d_share in self.decade_table.shares.items()
                )
                for name in self.first_table.shares
            }
            for g in groups
        }
        last = {g: self.last_tables[g].shares for g in groups}

        def inner(tables, keys):
            names = set.intersection(*(set(tables[k]) for k in keys))
            return sum(math.prod(tables[k][n] for k in keys) for n in names)

        s2 = sum(
            groups[g] * groups[h] * inner(first, (g, h)) * inner(last, (g, h))
            for g in groups
            for h in groups
        )
        s3 = sum(
            groups[g] * groups[h] * groups[k] * inner(first, (g, h, k)) * inner(last, (g, h, k))
            for g in groups
            for h in groups
            for k in groups
        )
        return s2, s3

    def heritage_agreement(self, threshold=0.5):
        """Expected share of full names whose first name and surname share a majority group.

        Only names where both parts have a group with at least ``threshold`` of their
        bearers count. Returns the expectation under the vocabulary and under independent
        first names and surnames, for comparison.
        """
        firsts = self.vocabulary["first_name_profiles"]
        lasts = self.vocabulary["last_name_groups"]

        def majority(profile):
            group, share = max(profile.items(), key=lambda kv: kv[1])
            return group if share >= threshold else None

        first_major = {n: majority(p["groups"]) for n, p in firsts.items()}
        last_major = {n: majority(p) for n, p in lasts.items()}
        joint, first_mass, last_mass = {}, {}, {}
        for g, g_share in self.group_table.shares.items():
            f_mass = {}
            for d, d_share in self.decade_table.shares.items():
                for name, p in self.first_tables[(g, d)].shares.items():
                    if first_major[name]:
                        f_mass[first_major[name]] = f_mass.get(first_major[name], 0) + d_share * p
            l_mass = {}
            for name, p in self.last_tables[g].shares.items():
                if last_major[name]:
                    l_mass[last_major[name]] = l_mass.get(last_major[name], 0) + p
            for a, fa in f_mass.items():
                first_mass[a] = first_mass.get(a, 0) + g_share * fa
                for b, lb in l_mass.items():
                    joint[(a, b)] = joint.get((a, b), 0) + g_share * fa * lb
            for b, lb in l_mass.items():
                last_mass[b] = last_mass.get(b, 0) + g_share * lb
        total = sum(joint.values())
        independent = sum(first_mass.get(a, 0) * last_mass.get(a, 0) for a in first_mass) / (
            sum(first_mass.values()) * sum(last_mass.values())
        )
        return sum(v for (a, b), v in joint.items() if a == b) / total, independent

    def majority_groups(self, threshold=0.5):
        def majority(profile):
            group, share = max(profile.items(), key=lambda kv: kv[1])
            return group if share >= threshold else None

        return (
            {n: majority(p["groups"]) for n, p in self.vocabulary["first_name_profiles"].items()},
            {n: majority(p) for n, p in self.vocabulary["last_name_groups"].items()},
        )


def pattern_family(pattern):
    return re.sub(r"\{(?:yy|yyyy|n)\}", "{d}", pattern)


def matches(pattern, email, name, nicknames=None, handles=None):
    """Whether ``email``'s local part can come from ``pattern`` for this name.

    ``nicknames`` are the first name's reviewed nicknames and ``handles`` the reviewed
    handle words; a pattern that uses them cannot match without them.
    """
    first, last = letters(name["first_name"]), letters(name["last_name"])
    regex = re.escape(pattern_family(pattern))
    for token, value in (
        ("first", first),
        ("last", last),
        ("f", first[:1]),
        ("l", last[:1]),
    ):
        regex = regex.replace(re.escape("{" + token + "}"), re.escape(value))
    regex = regex.replace(re.escape("{d}"), r"\d+")
    regex = regex.replace(re.escape("{nick}"), r"(?P<nick>[a-z]+)")
    regex = regex.replace(re.escape("{word}"), r"([a-z]+)")
    found = re.fullmatch(regex, email.partition("@")[0].lower())
    if found is None:
        return False
    groups = found.groupdict()
    if "nick" in groups and groups["nick"] not in (nicknames or ()):
        return False
    words = [g for i, g in enumerate(found.groups(), 1) if i != found.re.groupindex.get("nick")]
    return all(w in (handles or ()) for w in words)
