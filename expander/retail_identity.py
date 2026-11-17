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
