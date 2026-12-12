"""Can a reader tell generated records from real ones? Lexical two-sample tests.

Each record becomes a set of lexical features: value shapes, lengths, formats, categorical
business fields and consistency with the catalog. A count-based naive Bayes discriminator is
trained on part of a balanced real and generated sample and scored on the rest. A held-out
AUC of 0.5 means the records cannot be told apart from these features; 1.0 means every
generated record is recognizable. The label-permutation null shows how far from 0.5 chance
alone moves the AUC at this sample size. No embeddings or neural models are used.
"""

import math
import random
import re
from collections import Counter, defaultdict

from .retail_generation import address_shape, key_orders, sampling_tvd_bound, street_suffix
from .retail_identity import (
    PLACEHOLDER_DOMAINS,
    RealisticIdentities,
    decade_years,
    letters,
    matches,
    pattern_family,
)

PASS_AUC = 0.6


def shape(value):
    """Digits become 9 and letter runs become a, so formats compare without values."""
    return re.sub(r"[A-Za-z]+", "a", re.sub(r"\d", "9", str(value)))


def bucket(value):
    """Coarse log2 bucket for money and counts."""
    return "0" if value <= 0 else str(int(math.log2(value)))


def auc(scores, labels):
    """Probability that a random generated record scores above a random real one."""
    ranked = sorted(zip(scores, labels))
    rank_sum, i, positives = 0.0, 0, sum(labels)
    while i < len(ranked):
        j = i
        while j < len(ranked) and ranked[j][0] == ranked[i][0]:
            j += 1
        rank_sum += sum(1 for k in range(i, j) if ranked[k][1]) * (i + j + 1) / 2
        i = j
    negatives = len(labels) - positives
    if not positives or not negatives:
        return 0.5
    return (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def naive_bayes_auc(rows, labels, features, folds=5, seed=0):
    """Held-out AUC of a Laplace-smoothed categorical naive Bayes discriminator."""
    order = list(range(len(rows)))
    random.Random(seed).shuffle(order)
    scores = [0.0] * len(rows)
    for fold in range(folds):
        test = set(order[fold::folds])
        counts = {0: defaultdict(Counter), 1: defaultdict(Counter)}
        totals = Counter()
        values = defaultdict(set)
        for index in order:
            if index in test:
                continue
            totals[labels[index]] += 1
            for feature in features:
                value = rows[index].get(feature)
                counts[labels[index]][feature][value] += 1
                values[feature].add(value)
        for index in test:
            score = 0.0
            for feature in features:
                value = rows[index].get(feature)
                k = len(values[feature]) + 1
                p1 = (counts[1][feature][value] + 1) / (totals[1] + k)
                p0 = (counts[0][feature][value] + 1) / (totals[0] + k)
                score += math.log(p1 / p0)
            scores[index] = score
    return auc(scores, labels)


def two_sample(real, generated, *, seed=0, permutations=20):
    """Discriminator AUC with all features, each feature alone, and a permutation null."""
    rng = random.Random(seed)
    size = min(len(real), len(generated))
    real = rng.sample(real, size)
    generated = rng.sample(generated, size)
    rows = real + generated
    labels = [0] * size + [1] * size
    features = sorted({key for row in rows for key in row})
    overall = naive_bayes_auc(rows, labels, features, seed=seed)
    single = {f: naive_bayes_auc(rows, labels, [f], seed=seed) for f in features}
    null = []
    for i in range(permutations):
        shuffled = labels.copy()
        random.Random(seed + 1 + i).shuffle(shuffled)
        null.append(naive_bayes_auc(rows, shuffled, features, seed=seed))
    null.sort()
    return {
        "records_per_side": size,
        "auc": round(overall, 4),
        "null_auc_95th_percentile": round(null[int(0.95 * (len(null) - 1))], 4) if null else None,
        "passed": overall <= PASS_AUC,
        "most_revealing_features": [
            {"feature": f, "auc": round(a, 4)}
            for f, a in sorted(single.items(), key=lambda item: -item[1])[:8]
        ],
    }


def retail_user_features(user, orders):
    name = user["name"]
    first, last = name["first_name"], name["last_name"]
    local, _, domain = user["email"].partition("@")
    tokens = (first.lower(), last.lower())
    address = user["address"]
    number = address["address1"].split(" ", 1)[0]
    payments = list(user["payment_methods"].values())
    gift = [p["balance"] for p in payments if p["source"] == "gift_card"]
    return {
        "name_shape": shape(first) + " " + shape(last),
        "first_name_length": str(len(first)),
        "last_name_length": str(len(last)),
        "last_name_hyphenated": str("-" in last),
        "user_id_shape": shape(user["user_id"]),
        "user_id_from_name": str(user["user_id"].startswith("_".join(tokens) + "_")),
        "email_domain": domain,
        "email_local_shape": shape(local),
        "email_from_name": str(local.startswith(".".join(tokens))),
        "street_number_length": str(len(number)),
        # Compare the street's form, as names are compared, not membership in the seed's
        # 20 street names: a larger population needs more streets than a 500-customer seed.
        "street_suffix": street_suffix(address["address1"].split(" ", 1)[-1]),
        "suite_shape": shape(address["address2"]),
        "state": address["state"],
        "zip_first_digit_by_state": address["state"] + ":" + address["zip"][:1],
        "payment_method_count": str(len(payments)),
        "payment_sources": ",".join(sorted(p["source"] for p in payments)),
        "payment_id_shapes": ",".join(sorted(shape(p["id"]) for p in payments)),
        "card_brands": ",".join(sorted(p.get("brand", "") for p in payments if "brand" in p)),
        "gift_balance_bucket": ",".join(sorted(bucket(b) for b in gift)),
        "gift_balance_whole_dollars": str(all(float(b).is_integer() for b in gift)),
        "order_count": str(len(orders)),
        "order_statuses": ",".join(sorted(o["status"] for o in orders)),
    }


# Customer-facing personal fields. The seed fills them with placeholders: 30 first and 30
# last names, every email at example.com, a suite number on every address and 20 street
# names with five street types. A release with real-world identities departs from the seed
# here on purpose, so these features are reported separately and the identity checks below
# judge them instead.
PERSONAL_FEATURES = (
    "name_shape",
    "first_name_length",
    "last_name_length",
    "last_name_hyphenated",
    "email_domain",
    "email_local_shape",
    "email_from_name",
    "street_number_length",
    "street_suffix",
    "suite_shape",
)


def retail_order_features(order, user, catalog):
    items = order["items"]
    prices, available = [], []
    for item in items:
        variant = catalog.get(item["product_id"], {}).get("variants", {}).get(item["item_id"])
        prices.append(variant is not None and variant["price"] == item["price"])
        available.append(variant is not None and variant["available"])
    payments = order["payment_history"]
    total = sum(item["price"] for item in items)
    home = user["address"] if user else None
    features = {
        "order_id_shape": shape(order["order_id"]),
        "status": order["status"],
        "item_count": str(len(items)),
        "distinct_products": str(len({i["product_id"] for i in items})),
        "shipment_count": str(len(order["fulfillments"])),
        "tracking_shapes": ",".join(
            sorted(shape(t) for f in order["fulfillments"] for t in f["tracking_id"])
        ),
        "payment_pattern": ",".join(p["transaction_type"] for p in payments),
        "payment_source": ",".join(
            sorted({p["payment_method_id"].rsplit("_", 1)[0] for p in payments})
        ),
        "total_bucket": bucket(total),
        "paid_equals_item_total": str(
            all(abs(p["amount"] - round(total, 2)) < 0.005 for p in payments)
        ),
        "ships_to_profile": str(home is not None and order["address"] == home),
        "street_number_length": str(len(order["address"]["address1"].split(" ", 1)[0])),
        "cancel_reason": order.get("cancel_reason") or "",
        "prices_match_catalog": str(all(prices)),
        "items_currently_available": str(all(available)),
        "max_item_price_bucket": bucket(max((i["price"] for i in items), default=0)),
    }
    for item in items:
        features["product:" + item["name"]] = "yes"
    return features


def retail_fidelity(seed, generated, *, seed_value=0, permutations=20, personal=True):
    """Compare generated retail users and orders with the seed's, record by record.

    With ``personal=False`` the comparison leaves out ``PERSONAL_FEATURES`` and reports how
    far those fields depart from the seed's placeholders as ``personal_departures``.
    """
    catalog = seed["products"]

    def users(data):
        return [
            retail_user_features(u, [data["orders"][o] for o in u["orders"]])
            for u in data["users"].values()
        ]

    def orders(data):
        return [
            retail_order_features(o, data["users"].get(o["user_id"]), catalog)
            for o in data["orders"].values()
        ]

    def product_features(rows):
        names = {k for row in rows for k in row if k.startswith("product:")}
        return [{**row, **{n: row.get(n, "no") for n in names}} for row in rows]

    def without(rows, keep):
        return [{k: v for k, v in row.items() if (k in PERSONAL_FEATURES) == keep} for row in rows]

    real_orders, generated_orders = orders(seed), orders(generated)
    both = product_features(real_orders + generated_orders)
    real_orders, generated_orders = both[: len(real_orders)], both[len(real_orders) :]
    real_users, generated_users = users(seed), users(generated)
    result = {
        "method": __doc__.strip().split("\n\n")[1].replace("\n", " "),
        "pass_auc": PASS_AUC,
        "personal_fields_compared": personal,
    }
    if not personal:
        result["personal_departures"] = two_sample(
            without(real_users, True),
            without(generated_users, True),
            seed=seed_value,
            permutations=0,
        )
        result["personal_departures"].pop("passed")
        real_users, generated_users = (
            without(real_users, False),
            without(generated_users, False),
        )
        real_orders, generated_orders = (
            without(real_orders, False),
            without(generated_orders, False),
        )
    result["users"] = two_sample(
        real_users, generated_users, seed=seed_value, permutations=permutations
    )
    result["orders"] = two_sample(
        real_orders, generated_orders, seed=seed_value, permutations=permutations
    )
    return result


# Population checks. The classifier compares one record at a time, so it cannot see a
# population that is a tiled copy of the seed or that piles customers onto a few streets.
# Rates that depend on population size are measured on seed-sized random subsamples.
POPULATION_LIMITS = {
    "zip_sharing_max_difference": 0.08,
    "basket_repeat_max_difference": 0.03,
    "history_repeat_max_difference": 0.03,
    "shared_address_max_rate": 0.001,
    "top_street_max_share": 0.02,
    "natural_variation_p_range": (0.001, 0.999),
}


def regularized_gamma_q(a, x):
    """Upper regularized incomplete gamma Q(a, x), for chi-square p-values."""
    if x <= 0:
        return 1.0
    log_prefix = -x + a * math.log(x) - math.lgamma(a)
    if x < a + 1:
        term = total = 1 / a
        n = a
        for _ in range(1000):
            n += 1
            term *= x / n
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return max(0.0, 1 - total * math.exp(log_prefix))
    b, c, d = x + 1 - a, 1 / 1e-300, 1 / (x + 1 - a)
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        delta = d * c
        h *= delta
        if abs(delta - 1) < 1e-15:
            break
    return math.exp(log_prefix) * h


def chi_square_p(observed, seed_counts):
    """Goodness of fit of observed counts to the seed's shares. A p-value near 1 means the
    counts are closer to the seed's than a random sample's would be, as a tiled copy is."""
    n, total = sum(observed.values()), sum(seed_counts.values())
    if any(observed[k] for k in observed if not seed_counts.get(k)):
        return 0.0
    statistic = sum(
        (observed.get(k, 0) - n * c / total) ** 2 / (n * c / total) for k, c in seed_counts.items()
    )
    return regularized_gamma_q((len(seed_counts) - 1) / 2, statistic / 2)


def _shared_rate(values):
    counts = Counter(values)
    return sum(c for c in counts.values() if c > 1) / len(values)


def _subsampled(rng, records, size, measure, rounds):
    return sum(measure(rng.sample(records, size)) for _ in range(rounds)) / rounds


def history_fingerprint(user, orders):
    """A customer's history without identifiers or values: the wallet's payment method
    types, brands and gift card balances, and per order its status, basket size, which
    stored method paid and how the shipping address differs from the profile's."""
    methods = list(user["payment_methods"])
    return (
        tuple(
            (p["source"], p.get("brand"), p.get("balance"))
            for p in user["payment_methods"].values()
        ),
        tuple(
            (
                orders[oid]["status"],
                len(orders[oid]["items"]),
                tuple(
                    methods.index(t["payment_method_id"])
                    if t["payment_method_id"] in methods
                    else -1
                    for t in orders[oid]["payment_history"]
                ),
                address_shape(orders[oid]["address"], user["address"]),
            )
            for oid in user["orders"]
        ),
    )


def _repeated_histories(prints):
    """Share of customers with two or more orders whose history another customer repeats."""
    prints = [p for p in prints if len(p[1]) >= 2]
    return _shared_rate(prints) if prints else 0.0


def retail_population(seed, generated, *, seed_value=0, rounds=50):
    """Population-level comparison of generated retail customers and orders with the seed."""
    rng = random.Random(seed_value)
    seed_users, users = list(seed["users"].values()), list(generated["users"].values())
    seed_orders, orders = list(seed["orders"].values()), list(generated["orders"].values())

    def zips(group):
        return _shared_rate([u["address"]["zip"] for u in group])

    def baskets(group):
        return _shared_rate([tuple(sorted(i["item_id"] for i in o["items"])) for o in group])

    def address(a):
        return (a["address1"], a["address2"], a["city"], a["state"], a["zip"])

    limits = POPULATION_LIMITS
    low, high = limits["natural_variation_p_range"]
    zip_seed, zip_generated = (
        zips(seed_users),
        _subsampled(rng, users, len(seed_users), zips, rounds),
    )
    basket_seed, basket_generated = (
        baskets(seed_orders),
        _subsampled(rng, orders, len(seed_orders), baskets, rounds),
    )
    seed_prints = [history_fingerprint(u, seed["orders"]) for u in seed_users]
    prints = [history_fingerprint(u, generated["orders"]) for u in users]
    history_seed = _repeated_histories(seed_prints)
    history_generated = _subsampled(rng, prints, len(seed_users), _repeated_histories, rounds)
    homes = Counter(address(u["address"]) for u in seed_users + users)
    shared = sum(homes[address(u["address"])] > 1 for u in users) / len(users)
    streets = Counter(u["address"]["address1"].split(" ", 1)[-1] for u in users)
    top_street, top_count = streets.most_common(1)[0]
    variation = {
        "orders_per_customer": chi_square_p(
            Counter(len(u["orders"]) for u in users), Counter(len(u["orders"]) for u in seed_users)
        ),
        "order_status": chi_square_p(
            Counter(o["status"] for o in orders), Counter(o["status"] for o in seed_orders)
        ),
    }
    checks = {
        "zip_sharing": {
            "description": "Share of customers whose ZIP code another customer in a "
            "seed-sized sample also has",
            "seed": round(zip_seed, 4),
            "generated_subsample_mean": round(zip_generated, 4),
            "passed": abs(zip_generated - zip_seed) <= limits["zip_sharing_max_difference"],
        },
        "basket_repeats": {
            "description": "Share of orders whose exact basket repeats another order in a "
            "seed-sized sample",
            "seed": round(basket_seed, 4),
            "generated_subsample_mean": round(basket_generated, 4),
            "passed": abs(basket_generated - basket_seed) <= limits["basket_repeat_max_difference"],
        },
        "history_repeats": {
            "description": "Share of customers with two or more orders whose whole history, "
            "wallet and balances included, another customer in a seed-sized sample repeats",
            "seed": round(history_seed, 4),
            "generated_subsample_mean": round(history_generated, 4),
            "passed": abs(history_generated - history_seed)
            <= limits["history_repeat_max_difference"],
        },
        "shared_addresses": {
            "description": "Generated customers whose full address another customer has",
            "rate": round(shared, 6),
            "passed": shared <= limits["shared_address_max_rate"],
        },
        "street_concentration": {
            "description": "Largest share of generated customers on one street name",
            "street": top_street,
            "share": round(top_count / len(users), 4),
            "seed_share": round(
                Counter(u["address"]["address1"].split(" ", 1)[-1] for u in seed_users).most_common(
                    1
                )[0][1]
                / len(seed_users),
                4,
            ),
            "passed": top_count / len(users) <= limits["top_street_max_share"],
        },
        "natural_variation": {
            "description": "Chi-square p-values of generated counts against seed shares; "
            "near 1 means a tiled copy of the seed, near 0 a shifted mix",
            "p_values": {k: round(v, 6) for k, v in variation.items()},
            "passed": all(low <= v <= high for v in variation.values()),
        },
    }
    scale = {
        "customers": len(users),
        "cities": len({(u["address"]["state"], u["address"]["city"]) for u in users}),
        "zip_codes": len({u["address"]["zip"] for u in users}),
        "street_names": len(streets),
        "max_customers_per_zip": max(Counter(u["address"]["zip"] for u in users).values()),
        "states": len({u["address"]["state"] for u in users}),
    }
    return {
        "limits": {k: list(v) if isinstance(v, tuple) else v for k, v in limits.items()},
        "checks": checks,
        "scale": scale,
        "passed": all(c["passed"] for c in checks.values()),
    }


# Exact rules. The classifiers above score samples of a few hundred records, so a value that
# never occurs in the seed but marks a few percent of generated records, such as a card
# number starting with zero or a second shipment, barely moves their AUC while it
# identifies those records with certainty. These rules look at every generated record.
# A value the seed never has must not occur at all, unless a reviewed recipe declares the
# departure; a value the seed has must occur unless a population this size could easily
# miss it, that is unless fewer than ``EXACT_MISSING_EXPECTED`` records are expected.
EXACT_MISSING_EXPECTED = 7


def _first_digit(value):
    digits = re.sub(r"\D", "", str(value))
    return digits[:1] or "none"


def _key_orders(record, path):
    return sorted({f"{'/'.join(p)}:{','.join(k)}" for p, k in key_orders(record, path)})


def retail_user_rules(user, orders):
    methods = list(user["payment_methods"].values())
    cards = [p for p in methods if p["source"] == "credit_card"]
    gifts = [p for p in methods if p["source"] == "gift_card"]
    return {
        "key_order": _key_orders(user, ("users", "*")),
        "payment_method_count": [str(len(methods))],
        "wallet_sources": ["+".join(sorted(p["source"] for p in methods))],
        "card_brand": [str(p.get("brand")) for p in cards],
        "last_four_length": [str(len(str(p.get("last_four", "")))) for p in cards],
        "last_four_first_digit": [_first_digit(p.get("last_four", "")) for p in cards],
        "gift_balance": [p["balance"] for p in gifts],
        "gift_balance_whole_dollars": [str(float(p["balance"]).is_integer()) for p in gifts],
        "order_count": [str(len(user["orders"]))],
        "user_id_digits_first": [_first_digit(user["user_id"].rsplit("_", 1)[-1])],
        "payment_id_digits_first": [_first_digit(p["id"].rsplit("_", 1)[-1]) for p in methods],
    }


def retail_order_rules(order, user):
    items = [i["item_id"] for i in order["items"]]
    return {
        "key_order": _key_orders(order, ("orders", "*")),
        "status": [order["status"]],
        "item_count": [str(len(items))],
        "repeated_item": [str(len(set(items)) < len(items))],
        "fulfillment_count": [str(len(order["fulfillments"]))],
        "tracking_ids_per_fulfillment": [str(len(f["tracking_id"])) for f in order["fulfillments"]],
        "transactions": [",".join(t["transaction_type"] for t in order["payment_history"])],
        "payment_methods_per_order": [
            str(len({t["payment_method_id"] for t in order["payment_history"]}))
        ],
        "cancel_reason": [str(order.get("cancel_reason"))],
        "order_id_digits_first": [_first_digit(order["order_id"])],
        "tracking_id_first_digit": [
            _first_digit(t) for f in order["fulfillments"] for t in f["tracking_id"]
        ],
    }


# Numeric rules compare a value with the seed's range instead of its exact values.
EXACT_RANGES = ("gift_balance",)


def _rule_counts(rows):
    counts = {}
    for row in rows:
        for feature, values in row.items():
            counts.setdefault(feature, Counter()).update(values)
    return counts


def retail_departures(*, split_shipment_rate=0.0, repeated_items=False):
    """Exact-rule departures a retail build declares, from its generation settings."""
    departures = {}
    if split_shipment_rate:
        departures["orders.fulfillment_count"] = {
            "2": f"The recipe's split-shipments departure ships {split_shipment_rate:.0%} of "
            "processed or delivered orders with three or more items in two parts; no seed "
            "order has more than one fulfillment"
        }
    if not repeated_items:
        departures["orders.repeated_item"] = {
            "True": "The seed-policy audit rejects a basket that lists one item twice, as 7 "
            "of the 1,000 seed orders do, so generated baskets never repeat an item"
        }
    return departures


def retail_exact_rules(seed, generated, *, departures=None):
    """Values or shapes that never occur in the seed, record by record, and seed values the
    generated records never have.

    ``departures`` maps ``"users.feature"`` or ``"orders.feature"`` to values whose count
    may differ from the seed's for a reviewed reason: values the seed lacks that a recipe
    adds, or seed values a hard acceptance rule leaves out, each with its reason.
    """
    departures = departures or {}

    def rows(data):
        users, orders = data["users"], data["orders"]
        return (
            [retail_user_rules(u, orders) for u in users.values()],
            [retail_order_rules(o, users.get(o["user_id"], {})) for o in orders.values()],
        )

    seed_users, seed_orders = rows(seed)
    users, orders = rows(generated)
    checks = {}
    for table, seed_rows, generated_rows in (
        ("users", seed_users, users),
        ("orders", seed_orders, orders),
    ):
        seed_counts, counts = _rule_counts(seed_rows), _rule_counts(generated_rows)
        for feature in sorted(seed_counts.keys() | counts.keys()):
            name = f"{table}.{feature}"
            seen, observed = seed_counts.get(feature, Counter()), counts.get(feature, Counter())
            allowed = departures.get(name, {})
            if feature in EXACT_RANGES:
                low, high = (min(seen), max(seen)) if seen else (None, None)
                outside = {
                    str(v): c for v, c in observed.items() if low is None or not low <= v <= high
                }
                checks[name] = {
                    "seed_range": [low, high],
                    "outside_seed_range": sum(outside.values()),
                    "passed": not outside,
                }
                continue
            unseen = {v: c for v, c in observed.items() if v not in seen and v not in allowed}
            total, seed_total = sum(observed.values()), sum(seen.values())
            missing = {
                v: round(c / seed_total * total, 1)
                for v, c in seen.items()
                if not observed[v]
                and v not in allowed
                and c / seed_total * total >= EXACT_MISSING_EXPECTED
            }
            checks[name] = {
                "never_in_seed": unseen,
                "missing_from_generated": missing,
                "declared_departures": {
                    v: {"count": observed[v], "reason": r} for v, r in allowed.items()
                },
                "passed": not unseen and not missing,
            }
    return {
        "description": "Generated values the seed never has, and seed values generated "
        "records never have though a population this size would",
        "missing_expected_count": EXACT_MISSING_EXPECTED,
        "checks": checks,
        "failed": sorted(k for k, v in checks.items() if not v["passed"]),
        "passed": all(c["passed"] for c in checks.values()),
    }


def retail_identities(seed, generated, vocabulary, *, geography=None, z=3):
    """Do generated customers look like a real retailer's customers, as a table?

    Emails and home addresses must be unique, no email may use a placeholder domain, and
    full names may repeat only as often as independent draws from the vocabulary would
    repeat them. The mix of email providers, email formats and second address lines must
    stay within sampling noise of what the reviewed vocabulary expects for these customers'
    states, names and cities. With a version 2 vocabulary, first names and surnames must
    share a heritage group as often as the vocabulary expects, email birth years must fit
    the first name, and regional internet providers must serve the customer's state. With
    ``geography``, every ZIP code must be a residential one of its city, and house and unit
    numbers must fit the city and the unit form.
    """
    users = list(generated["users"].values())
    orders = list(generated["orders"].values())
    seed_users = list(seed["users"].values())
    model = RealisticIdentities(vocabulary)

    def full_name(u):
        return (letters(u["name"]["first_name"]), letters(u["name"]["last_name"]))

    def address(a):
        return (a["address1"], a["address2"], a["city"], a["state"], a["zip"])

    def binomial(observed, expected_share, total):
        bound = z * math.sqrt(max(expected_share * (1 - expected_share), 1e-12) / total)
        share = observed / total
        return {
            "observed": round(share, 5),
            "expected": round(expected_share, 5),
            "bound": round(bound, 5),
            "passed": abs(share - expected_share) <= bound,
        }

    names = Counter(full_name(u) for u in users)
    seed_names = {full_name(u) for u in seed_users}
    emails = Counter(u["email"].casefold() for u in users)
    seed_emails = {u["email"].casefold() for u in seed_users}
    homes = Counter(address(u["address"]) for u in seed_users + users)
    owners = {}
    for data in (seed, generated):
        for o in data["orders"].values():
            owners.setdefault(address(o["address"]), set()).add(o["user_id"])
        for key, u in data["users"].items():
            owners.setdefault(address(u["address"]), set()).add(key)
    shared_shipping = sum(len(owners[address(o["address"])]) > 1 for o in orders) / len(orders)

    def mix(observed, expected):
        total = sum(observed.values())
        tvd = (
            sum(
                abs(observed.get(k, 0) / total - expected.get(k, 0))
                for k in observed.keys() | expected.keys()
            )
            / 2
        )
        bound = sampling_tvd_bound(list(expected.values()), total, z)
        return {"tvd": round(tvd, 5), "bound": round(bound, 5), "passed": tvd <= bound}

    # Full names repeat as independent draws would: the number of pairs of customers who
    # share one has mean C(N, 2) * S2 and a variance from S2 and S3.
    n = len(users)
    s2, s3 = model.collision_moments()
    pairs = n * (n - 1) / 2
    expected_pairs = pairs * s2
    variance = pairs * (s2 - s2**2) + n * (n - 1) * (n - 2) * (s3 - s2**2)
    observed_pairs = sum(c * (c - 1) // 2 for c in names.values())
    pair_bound = z * math.sqrt(max(variance, expected_pairs, 1))

    # Expected provider and format mixes for these customers' states and names.
    expected_domains, expected_families = Counter(), Counter()
    for u in users:
        for domain, share in model.domain_shares(u["address"]["state"]).shares.items():
            expected_domains[domain] += share / n
        for pattern, share in model.pattern_shares(u["name"]).shares.items():
            expected_families[pattern_family(pattern)] += share / n
    # Formats in vocabulary order, so the most specific listed format wins below.
    expected_families = {
        f: expected_families[f]
        for f in dict.fromkeys(pattern_family(p) for p in model.patterns)
        if f in expected_families
    }
    handles = set(model.handles.values) if model.handles else set()
    observed_families = Counter()
    for u in users:
        nicknames = model.nicknames.get(u["name"]["first_name"], ())
        found = [
            f
            for f in expected_families
            if matches(f, u["email"], u["name"], nicknames=nicknames, handles=handles)
        ]
        # An email that fits several formats (an initial that is also the whole name)
        # counts for the most specific one listed first in the vocabulary.
        observed_families[found[0] if found else "other"] += 1

    def unit_share(u):
        profile = (geography or {}).get("states", {}).get(u["address"]["state"], {})
        share = profile.get(u["address"]["city"], {}).get("unit_share")
        if share is None:
            return 1 - vocabulary["address2_forms"].get("none", 0)
        return share

    expected_unit = sum(unit_share(u) for u in users) / n
    checks = {
        "full_name_repeats": {
            "description": "Pairs of generated customers who share a full name, against "
            "independent draws from the vocabulary",
            "pairs": observed_pairs,
            "expected_pairs": round(expected_pairs, 1),
            "bound": round(pair_bound, 1),
            "same_as_seed": sum(n in seed_names for n in names),
            "passed": abs(observed_pairs - expected_pairs) <= pair_bound
            and not any(n in seed_names for n in names),
        },
        "unique_emails": {
            "repeated": sum(c - 1 for c in emails.values()),
            "same_as_seed": sum(e in seed_emails for e in emails),
        },
        "placeholder_emails": {
            "count": sum(e.rpartition("@")[2] in PLACEHOLDER_DOMAINS for e in emails)
        },
        "unique_home_addresses": {"shared": sum(homes[address(u["address"])] > 1 for u in users)},
        "shipping_addresses_of_other_customers": {
            "rate": round(shared_shipping, 6),
            "limit": 0.001,
            "passed": shared_shipping <= 0.001,
        },
        "email_providers": mix(
            Counter(e.rpartition("@")[2] for e in emails),
            {k: v for k, v in expected_domains.items() if v > 0},
        ),
        "email_formats": mix(observed_families, dict(expected_families)),
        "second_address_line": binomial(
            sum(bool(u["address"]["address2"]) for u in users), expected_unit, n
        ),
    }
    checks["unique_emails"]["passed"] = not any(checks["unique_emails"].values())
    checks["placeholder_emails"]["passed"] = not checks["placeholder_emails"]["count"]
    checks["unique_home_addresses"]["passed"] = not checks["unique_home_addresses"]["shared"]
    regions = vocabulary.get("email_domain_regions", {})
    checks["regional_email_providers"] = {
        "description": "Customers whose regional internet provider does not serve their state",
        "outside_footprint": sum(
            u["address"]["state"] not in regions[e.rpartition("@")[2]]["states"]
            for u in users
            if (e := u["email"].casefold()).rpartition("@")[2] in regions
        ),
    }
    checks["regional_email_providers"]["passed"] = not checks["regional_email_providers"][
        "outside_footprint"
    ]
    if model.profiled:
        checks.update(_name_coherence(model, users, z))
    if geography is not None:
        checks.update(_address_forms(geography, vocabulary, users, orders))
    scale = {
        "customers": len(users),
        "distinct_first_names": len({u["name"]["first_name"] for u in users}),
        "distinct_last_names": len({u["name"]["last_name"] for u in users}),
        "email_providers": len({e.rpartition("@")[2] for e in emails}),
        "most_common_last_name": Counter(u["name"]["last_name"] for u in users).most_common(1)[0],
        "most_common_full_name": Counter(
            f"{u['name']['first_name']} {u['name']['last_name']}" for u in users
        ).most_common(1)[0],
    }
    return {
        "checks": checks,
        "scale": scale,
        "passed": all(c["passed"] for c in checks.values()),
    }


# An email birth year is implausible for a first name when fewer than this share of the
# people with that name were born in that decade.
IMPLAUSIBLE_DECADE_SHARE = 0.02
IMPLAUSIBLE_BIRTH_YEAR_LIMIT = 0.05


def email_birth_year(local):
    """The birth year a reader would see in an email's local part: a final 19xx or 200x,
    or final two digits after a letter read as 1940 to 2006, else None."""
    four = re.search(r"(?<!\d)(19[4-9]\d|200[0-6])$", local)
    if four:
        return int(four.group(1))
    two = re.search(r"[a-z._](\d\d)$", local.lower())
    if not two:
        return None
    value = int(two.group(1))
    if value >= 40:
        return 1900 + value
    return 2000 + value if value <= 6 else None


def _name_coherence(model, users, z):
    """Heritage and birth-decade coherence of names and email birth years."""
    first_major, last_major = model.majority_groups()
    expected, independent = model.heritage_agreement()
    both = [
        (first_major.get(u["name"]["first_name"]), last_major.get(u["name"]["last_name"]))
        for u in users
    ]
    both = [(a, b) for a, b in both if a and b]
    agree = sum(a == b for a, b in both)
    share = agree / len(both) if both else 0.0
    bound = z * math.sqrt(expected * (1 - expected) / max(len(both), 1))
    profiles = model.vocabulary["first_name_profiles"]
    decades = {d: decade_years(d) for d in model.decade_table.values}
    implausible = with_year = 0
    for u in users:
        local = u["email"].partition("@")[0]
        year = email_birth_year(local)
        profile = profiles.get(u["name"]["first_name"])
        if year is None or profile is None:
            continue
        decade = next(d for d, (low, high) in decades.items() if low <= year <= high)
        with_year += 1
        implausible += profile["decades"][decade] < IMPLAUSIBLE_DECADE_SHARE
    rate = implausible / with_year if with_year else 0.0
    return {
        "heritage_coherence": {
            "description": "Customers whose first name and surname belong mostly to the same "
            "heritage group, among those where both do",
            "observed": round(share, 4),
            "expected": round(expected, 4),
            "independent_names": round(independent, 4),
            "bound": round(bound, 4),
            "customers": len(both),
            "passed": abs(share - expected) <= bound,
        },
        "birth_year_coherence": {
            "description": "Emails ending in what reads as a birth year, in a decade when "
            "fewer than "
            f"{IMPLAUSIBLE_DECADE_SHARE:.0%} of the people with that first name were born",
            "emails_with_year": with_year,
            "implausible": implausible,
            "rate": round(rate, 4),
            "limit": IMPLAUSIBLE_BIRTH_YEAR_LIMIT,
            "passed": rate <= IMPLAUSIBLE_BIRTH_YEAR_LIMIT,
        },
    }


def _address_forms(geography, vocabulary, users, orders):
    """Every ZIP code residential and in its city; house and unit numbers in range."""
    cities = geography["states"]
    addresses = [u["address"] for u in users] + [o["address"] for o in orders]
    zips = {
        (state, city): set(entry.get("zip_codes", ()))
        for state, entries in cities.items()
        for city, entry in entries.items()
    }
    bad_zip = sum(a["zip"] not in zips.get((a["state"], a["city"]), ()) for a in addresses)
    national = vocabulary["house_number_digits"]
    bad_house = 0
    for a in addresses:
        entry = cities.get(a["state"], {}).get(a["city"], {})
        number = a["address1"].split(" ", 1)[0]
        digits = entry.get("house_number_digits") or national
        bad_house += (
            not number.isdigit()
            or not digits.get(str(len(number)))
            or int(number) > entry.get("house_number_max", 10**6)
        )
    units = vocabulary.get("unit_numbers", {})
    bad_unit = 0
    for a in addresses:
        if not a["address2"]:
            continue
        found = [
            form
            for form in units
            if re.fullmatch(
                re.escape(form)
                .replace(re.escape("{n}"), r"(\d+)")
                .replace(re.escape("{L}"), "[A-Z]"),
                a["address2"],
            )
        ]
        if not found:
            bad_unit += 1
            continue
        numbers = re.findall(r"\d+", a["address2"])
        bad_unit += any(int(x) > units[found[0]]["maximum"] or int(x) < 1 for x in numbers)
    return {
        "residential_zip_codes": {
            "description": "Home and shipping ZIP codes that are not a residential ZIP code "
            "of the address's city in the reviewed vocabulary",
            "count": bad_zip,
            "passed": not bad_zip,
        },
        "house_numbers": {
            "description": "House numbers whose length the city never has or above the "
            "city's largest",
            "count": bad_house,
            "passed": not bad_house,
        },
        "unit_numbers": {
            "description": "Second address lines in no reviewed form or with a number "
            "outside the form's range",
            "count": bad_unit,
            "passed": not bad_unit,
        },
    }
