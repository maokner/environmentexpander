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
        "null_auc_95th_percentile": round(null[int(0.95 * (len(null) - 1))], 4),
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
        "street_name": address["address1"].split(" ", 1)[-1],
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


def retail_fidelity(seed, generated, *, seed_value=0, permutations=20):
    """Compare generated retail users and orders with the seed's, record by record."""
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

    real_orders, generated_orders = orders(seed), orders(generated)
    both = product_features(real_orders + generated_orders)
    real_orders, generated_orders = both[: len(real_orders)], both[len(real_orders) :]
    return {
        "method": __doc__.strip().split("\n\n")[1].replace("\n", " "),
        "pass_auc": PASS_AUC,
        "users": two_sample(
            users(seed), users(generated), seed=seed_value, permutations=permutations
        ),
        "orders": two_sample(
            real_orders, generated_orders, seed=seed_value, permutations=permutations
        ),
    }
