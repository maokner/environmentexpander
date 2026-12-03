"""Seeded email variation and auditable classification from actual customer records."""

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


EMAIL_TOKEN = re.compile(r"\{(first|last|f|l|yy|yyyy|n)\}")
UNIT_TOKEN = re.compile(r"\{(n|L)\}")
PLACEHOLDER_DOMAINS = ("example.com", "example.org", "example.net", "test.com")


def letters(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", value.lower())


class RealisticIdentities:
    """Names, emails and address lines like a real US retailer's customers.

    Values come from a reviewed vocabulary: frequency-weighted first and last names, email
    providers and local-part formats with their shares, second address line forms and house
    number lengths. Full names and emails are unique across the seed and every generated
    customer. Email formats are templates over a fixed set of tokens, so nothing drafted by
    a model is executed.
    """

    def __init__(self, vocabulary, existing_users=()):
        if not vocabulary.get("reviewed"):
            raise ValueError("Review the identity vocabulary before generating with it")
        self.vocabulary = vocabulary
        self.first, self.first_weights = zip(*vocabulary["first_names"].items())
        self.last, self.last_weights = zip(*vocabulary["last_names"].items())
        self.domains, self.domain_weights = zip(*vocabulary["email_domains"].items())
        self.patterns, self.pattern_weights = zip(*vocabulary["email_patterns"].items())
        self.units, self.unit_weights = zip(*vocabulary["address2_forms"].items())
        self.digits, self.digit_weights = zip(*vocabulary["house_number_digits"].items())
        for pattern in self.patterns:
            if EMAIL_TOKEN.sub("", pattern).strip("._") or not EMAIL_TOKEN.search(pattern):
                raise ValueError(f"Unsupported email pattern {pattern!r}")
        self.names = {
            (letters(u["name"]["first_name"]), letters(u["name"]["last_name"]))
            for u in existing_users
        }
        self.emails = {u["email"].casefold() for u in existing_users}

    def name(self, rng):
        for _ in range(10000):
            first = rng.choices(self.first, self.first_weights)[0]
            last = rng.choices(self.last, self.last_weights)[0]
            key = (letters(first), letters(last))
            if key not in self.names:
                self.names.add(key)
                return {"first_name": first, "last_name": last}
        raise ValueError("The identity vocabulary cannot supply another unique full name")

    def email(self, name, rng):
        first, last = letters(name["first_name"]), letters(name["last_name"])
        year = rng.randint(1945, 2006)
        for _ in range(1000):
            values = {
                "first": first,
                "last": last,
                "f": first[0],
                "l": last[0],
                "yy": f"{year % 100:02d}",
                "yyyy": str(year),
                "n": str(rng.randint(1, 10 ** rng.randint(1, 3) - 1)),
            }
            pattern = rng.choices(self.patterns, self.pattern_weights)[0]
            local = EMAIL_TOKEN.sub(lambda m, v=values: v[m.group(1)], pattern)
            email = f"{local}@{rng.choices(self.domains, self.domain_weights)[0]}"
            if email.casefold() not in self.emails:
                self.emails.add(email.casefold())
                return email
        raise ValueError("Cannot allocate a unique email within the retry budget")

    def house_number(self, rng):
        digits = int(rng.choices(self.digits, self.digit_weights)[0])
        return str(rng.randint(1 if digits == 1 else 10 ** (digits - 1), 10**digits - 1))

    def address2(self, rng):
        form = rng.choices(self.units, self.unit_weights)[0]
        if form == "none":
            return ""
        # Unit numbers: mostly one to three digits, letters A to F.
        number = str(rng.randint(1, 10 ** rng.choices((1, 2, 3, 4), (25, 35, 30, 10))[0] - 1))
        return UNIT_TOKEN.sub(lambda m: number if m.group(1) == "n" else rng.choice("ABCDEF"), form)


def pattern_family(pattern):
    return re.sub(r"\{(?:yy|yyyy|n)\}", "{d}", pattern)


def matches(pattern, email, name):
    """Whether ``email``'s local part can come from ``pattern`` for this name."""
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
    return re.fullmatch(regex, email.partition("@")[0].lower()) is not None
