"""Synthetic email presentation and generation quality checks."""

import copy
import hashlib
import re
import unicodedata
from collections import Counter

DOMAINS = (
    "gmail.com",
    "outlook.com",
    "yahoo.com",
    "icloud.com",
    "hotmail.com",
    "proton.me",
    "aol.com",
    "live.com",
    "fastmail.com",
    "mail.com",
    "hey.com",
    "gmx.com",
)
FORMATS = (
    "first.last",
    "first_last",
    "first-last",
    "firstlast",
    "flast",
    "firstl",
    "first.lastNN",
    "last.first",
)
EMAIL = re.compile(
    r"[a-z0-9]+(?:[._+-]?[a-z0-9]+)*@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}\Z",
    re.IGNORECASE,
)


def token(value):
    return re.sub(
        r"[^a-z0-9]",
        "",
        unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower(),
    )


def local_part(name, style, suffix):
    first = token(name["first_name"]) or "customer"
    last = token(name["last_name"]) or "member"
    return (
        f"{first}.{last}",
        f"{first}_{last}",
        f"{first}-{last}",
        f"{first}{last}",
        f"{first[0]}{last}",
        f"{first}{last[0]}",
        f"{first}.{last}{suffix}",
        f"{last}.{first}",
    )[style]


def placeholder_domain(domain):
    roots = ("example.com", "example.org", "example.net", "invalid", "test")
    return domain == "test.com" or any(
        domain == root or domain.endswith("." + root) for root in roots
    )


def presentation_customers(additions):
    """Return a copy with stable, varied fictional emails; never rewrite frozen evidence."""
    result = copy.deepcopy(additions)
    used = {
        u["email"].casefold()
        for u in result["users"].values()
        if not placeholder_domain(u["email"].rpartition("@")[2].lower())
    }
    for uid, user in sorted(result["users"].items()):
        if not placeholder_domain(user["email"].rpartition("@")[2].lower()):
            continue
        seed = int(hashlib.sha256(uid.encode()).hexdigest(), 16)
        local = local_part(user["name"], seed % len(FORMATS), 10 + seed % 90)
        domain = DOMAINS[(seed // len(FORMATS)) % len(DOMAINS)]
        email = f"{local}@{domain}"
        counter = 2
        while email in used:
            email = f"{local}{counter}@{domain}"
            counter += 1
        user["email"] = email
        used.add(email)
    return result


def email_style(user):
    local = user["email"].split("@", 1)[0].lower()
    for style in range(len(FORMATS)):
        expected = local_part(user["name"], style, "")
        if local == expected or (style == 6 and re.fullmatch(re.escape(expected) + r"\d+", local)):
            return FORMATS[style]
        if style not in {0, 6} and re.fullmatch(re.escape(expected) + r"\d+", local):
            return FORMATS[style]
    return "other"


def customer_quality(original, additions):
    """Reject repetitive identities and placeholder emails before accepting model output."""
    users = list(additions["users"].values())
    errors = []
    seen_names = {
        (token(u["name"]["first_name"]), token(u["name"]["last_name"]))
        for u in original["users"].values()
    }
    seen_emails = {u["email"].casefold() for u in original["users"].values()}
    domains, styles = Counter(), Counter()
    for user in users:
        name = (token(user["name"]["first_name"]), token(user["name"]["last_name"]))
        if not all(name) or name in seen_names:
            errors.append("Customer full names must be distinct across the run, regardless of ZIP")
        seen_names.add(name)
        email = user["email"].casefold()
        if not EMAIL.fullmatch(email) or email in seen_emails:
            errors.append("Customer emails must be valid and unique across the run")
        seen_emails.add(email)
        domain = email.rpartition("@")[2]
        if placeholder_domain(domain):
            errors.append("Placeholder email domains are not accepted")
        domains[domain] += 1
        styles[email_style(user)] += 1
    count = len(users)
    if count >= 2:
        if len(domains) < min(4, count):
            errors.append(
                "Use at least four email domains per ten customers, or one per customer in smaller batches"
            )
        if max(domains.values(), default=0) > max(1, int(count * 0.4)):
            errors.append("No email domain may exceed 40% of a batch")
        if len(styles.keys() - {"other"}) < min(3, count):
            errors.append("Use at least three distinct name-derived email formats per batch")
    return {
        "passed": not errors,
        "errors": sorted(set(errors)),
        "email_domains": dict(domains),
        "email_formats": dict(styles),
    }
