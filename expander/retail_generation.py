"""Coherent retail expansion using catalog variants, balanced sampling, and strict audits."""

import copy
import json
import math
import random
import re
from collections import Counter, defaultdict
from decimal import Decimal

from .benchmark_quality import basket_signature, quality_report
from .customer_identity import token
from .retail_identity import DOMAINS, FORMATS, RealisticIdentities, varied_email


def cents(value):
    return int((Decimal(str(value)) * 100).quantize(Decimal(1)))


def amount(value):
    return float(Decimal(value) / 100)


def mode(values, default):
    counts = Counter(values)
    return counts.most_common(1)[0][0] if counts else default


def random_digits(rng, length):
    return str(rng.randint(10 ** (length - 1), 10**length - 1))


class SeedShapes:
    """Identifier and number formats measured on the seed, so new values look the same."""

    def __init__(self, reference):
        orders = list(reference["orders"])
        payments = [p for u in reference["users"].values() for p in u["payment_methods"]]
        tracking = [
            t
            for o in reference["orders"].values()
            for f in o["fulfillments"]
            for t in f["tracking_id"]
        ]
        users = list(reference["users"].values())
        addresses = [u["address"] for u in users] + [
            o["address"] for o in reference["orders"].values()
        ]
        self.order_prefix = mode((re.match(r"\D*", o).group() for o in orders), "#W")
        self.order_digits = mode((len(re.sub(r"\D", "", o)) for o in orders), 7)
        self.payment_digits = mode((len(p.rsplit("_", 1)[-1]) for p in payments), 7)
        self.tracking_digits = mode((len(t) for t in tracking), 12)
        self.street_number_lengths = [
            len(a["address1"].split(" ", 1)[0])
            for a in addresses
            if a["address1"].split(" ", 1)[0].isdigit()
        ] or [3]
        self.user_id_digits = mode(
            (len(k.rsplit("_", 1)[-1]) for k in reference["users"] if "_" in k), 4
        )
        emails = [u["email"] for u in users]
        self.email_domain = mode((e.rpartition("@")[2] for e in emails), "example.com")
        self.email_digits = mode(
            (len(m.group()) for e in emails if (m := re.search(r"\d+(?=@)", e))), 4
        )

    def street_number(self, rng):
        return random_digits(rng, rng.choice(self.street_number_lengths))

    def renumber(self, text, rng):
        """Replace each run of digits with random digits of the same length."""
        return re.sub(r"\d+", lambda m: random_digits(rng, len(m.group())), text)


class Identifiers:
    def __init__(self, original, shapes=None, rng=None):
        self.used = set(original["orders"]) | set(original["users"])
        for user in original["users"].values():
            self.used.update(user["payment_methods"])
        for order in original["orders"].values():
            for shipment in order["fulfillments"]:
                self.used.update(shipment["tracking_id"])
        self.counter = Counter()
        self.shapes, self.rng = shapes, rng

    def new(self, kind):
        if self.shapes is not None:
            return self.new_like_seed(kind)
        while True:
            self.counter[kind] += 1
            number = self.counter[kind]
            key = (
                f"#W{20_000_000 + number}"
                if kind == "order"
                else str(900_000_000_000 + number)
                if kind == "tracking"
                else f"{kind}_{20_000_000 + number}"
            )
            if key not in self.used:
                self.used.add(key)
                return key

    def new_like_seed(self, kind):
        shapes, rng = self.shapes, self.rng
        while True:
            key = (
                shapes.order_prefix + random_digits(rng, shapes.order_digits)
                if kind == "order"
                else random_digits(rng, shapes.tracking_digits)
                if kind == "tracking"
                else f"{kind}_{random_digits(rng, shapes.payment_digits)}"
            )
            if key not in self.used:
                self.used.add(key)
                return key


SHIPPED = ("processed", "delivered")


def sampling_tvd_bound(shares, samples, z=3):
    """Total variation distance a sample of ``samples`` draws stays within, at z sigmas."""
    return z * sum(math.sqrt(p * (1 - p) / samples) for p in shares) / 2


CANCEL_REASONS = ("no longer needed", "ordered by mistake")


def address_shape(address, home):
    """How a shipping address differs from the customer's profile address."""
    if address == home:
        return "profile"
    if address["state"] != home["state"]:
        return "other_state"
    if address["city"] != home["city"]:
        return "same_state_other_city"
    return "same_city_other_street"


def order_skeleton(order, home, method=None):
    """The parts of an order a customer history is built from, without its identifiers."""
    return {
        "status": order["status"],
        "size": len(order["items"]),
        "shape": address_shape(order["address"], home),
        "transactions": [t["transaction_type"] for t in order["payment_history"]],
        "method": method,
        "fulfilled": bool(order["fulfillments"]),
        "cancel_reason": order.get("cancel_reason"),
    }


class HistoryModel:
    """Customer histories sampled from distributions fitted to the seed.

    Copying whole seed histories tiles the seed: every new customer repeats one seed
    customer's wallet and order sequence exactly. Instead the parts are drawn separately. A
    seed customer gives the wallet (payment method types and card brands, in their stored
    order) and the number of orders together, because seed customers who hold PayPal place
    more orders. Each order's paying method is any of the wallet's methods with equal chance,
    as in the seed, where orders are spread evenly over a customer's methods. Its status,
    basket size, shipping address shape, transactions and fulfillment are drawn jointly from
    the seed orders paid with that kind of method, since status depends on it: few processed
    seed orders are paid by credit card. Seed baskets repeat an
    item at the seed's rate, and gift card balances are whole dollars drawn from the seed's
    balances, smoothed by a few dollars and kept within the seed's range.
    """

    BALANCE_SMOOTHING_DOLLARS = 3

    def __init__(self, reference):
        users = list(reference["users"].values())
        orders = reference["orders"]
        self.wallets = [list(u["payment_methods"].values()) for u in users]
        self.customers = [(wallet, len(u["orders"])) for wallet, u in zip(self.wallets, users)]
        self.orders = [
            order_skeleton(orders[oid], u["address"]) for u in users for oid in u["orders"]
        ]
        self.orders_by_source = defaultdict(list)
        for user in users:
            for oid in user["orders"]:
                paid_with = orders[oid]["payment_history"][0]["payment_method_id"]
                source = user["payment_methods"][paid_with]["source"]
                self.orders_by_source[source].append(order_skeleton(orders[oid], user["address"]))
        multi = [o for o in orders.values() if len(o["items"]) > 1]
        repeated = sum(len({i["item_id"] for i in o["items"]}) < len(o["items"]) for o in multi)
        self.repeat_item_rate = repeated / len(multi) if multi else 0.0
        self.balances = sorted(
            cents(p["balance"])
            for wallet in self.wallets
            for p in wallet
            if p["source"] == "gift_card"
        )
        self.balance_range = (self.balances[0], self.balances[-1]) if self.balances else (0, 0)
        self.whole_dollars = all(b % 100 == 0 for b in self.balances)

    def history(self, rng):
        """A wallet of seed payment method templates and a list of order skeletons."""
        wallet, count = rng.choice(self.customers)
        plan = []
        for _ in range(count):
            method = rng.choice(wallet)
            step = dict(rng.choice(self.orders_by_source[method["source"]]))
            step["method"] = method["id"]
            plan.append(step)
        return wallet, plan

    def gift_balance(self, rng):
        low, high = self.balance_range
        value = rng.choice(self.balances)
        step = 100 if self.whole_dollars else 1
        value += step * rng.randint(-self.BALANCE_SMOOTHING_DOLLARS, self.BALANCE_SMOOTHING_DOLLARS)
        return min(max(value, low), high)

    def summary(self):
        return {
            "seed_wallets": len(self.wallets),
            "seed_order_skeletons": len(self.orders),
            "repeat_item_rate": round(self.repeat_item_rate, 5),
            "gift_balance_range": [amount(v) for v in self.balance_range],
            "gift_balance_whole_dollars": self.whole_dollars,
            "gift_balance_smoothing_dollars": self.BALANCE_SMOOTHING_DOLLARS,
        }


# Dictionaries keyed by identifiers rather than by field names.
COLLECTIONS = {
    ("users",),
    ("orders",),
    ("products",),
    ("users", "*", "payment_methods"),
    ("products", "*", "variants"),
}

# Dictionaries copied from the product catalog, whose key order is the catalog entry's.
CATALOG_COPIES = {("orders", "*", "items", "[]", "options")}


def key_orders(value, path=(), found=None):
    """Every dictionary's key order, by path and key set, with collections and list
    positions abstracted, as a Counter of ``(path, keys)``."""
    found = Counter() if found is None else found
    if isinstance(value, dict):
        collection = path in COLLECTIONS
        if not collection:
            found[(path, tuple(value))] += 1
        for key, child in value.items():
            key_orders(child, path + ("*" if collection else key,), found)
    elif isinstance(value, list):
        for child in value:
            key_orders(child, path + ("[]",), found)
    return found


def seed_key_order(reference):
    """The seed's key order for each path and key set."""
    orders = {}
    for (path, keys), _ in key_orders(reference).most_common():
        orders.setdefault((path, frozenset(keys)), keys)
    return orders


def conform_keys(value, orders, path=()):
    """A copy of ``value`` whose dictionaries list their keys in the seed's order.

    Catalog copies keep their catalog key order, which varies by product as in the seed.
    """
    if path in CATALOG_COPIES:
        return value
    if isinstance(value, dict):
        collection = path in COLLECTIONS
        keys = list(value)
        if not collection:
            keys = list(orders.get((path, frozenset(keys)), keys))
        return {k: conform_keys(value[k], orders, path + ("*" if collection else k,)) for k in keys}
    if isinstance(value, list):
        return [conform_keys(v, orders, path + ("[]",)) for v in value]
    return value


def interleave(existing, added, rng):
    """A uniformly random merge of two sequences that keeps each one's own order."""
    slots = [True] * len(existing) + [False] * len(added)
    rng.shuffle(slots)
    existing, added = iter(existing), iter(added)
    return [next(existing) if slot else next(added) for slot in slots]


def shuffled_histories(histories, rng):
    """Every new order in a uniformly random global order, keeping each customer's own
    order sequence, so a customer's orders are spread through the table as in the seed."""
    owners = [user for user, orders in histories.items() for _ in orders]
    rng.shuffle(owners)
    remaining = {user: iter(orders) for user, orders in histories.items()}
    return [next(remaining[user]) for user in owners]


class Deck:
    """Shuffled cycles over immutable seed records, preserving each cycle's frequencies."""

    def __init__(self, items, rng):
        self.items, self.rng, self.cards = list(items), rng, []

    def draw(self, accept=None):
        for _ in range(2):
            if not self.cards:
                self.cards = self.items.copy()
                self.rng.shuffle(self.cards)
            for index in range(len(self.cards) - 1, -1, -1):
                if accept is None or accept(self.cards[index]):
                    return self.cards.pop(index)
            self.cards = []
        raise ValueError("No seed record satisfies the template requirements")


class Geography:
    """Alternate shipping addresses reuse seed geographic tuples with new street numbers."""

    def __init__(self, reference, shapes=None):
        self.shapes = shapes
        addresses = [u["address"] for u in reference["users"].values()] + [
            o["address"] for o in reference["orders"].values()
        ]
        self.tuples = sorted({(a["country"], a["state"], a["city"], a["zip"]) for a in addresses})
        self.streets = sorted(
            {a["address1"].split(" ", 1)[1] for a in addresses if " " in a["address1"]}
        )
        self.suites = sorted({a["address2"] for a in addresses})

    def candidates(self, home, shape):
        country, state, city, zip_code = (
            home["country"],
            home["state"],
            home["city"],
            home["zip"],
        )
        return [
            t
            for t in self.tuples
            if t[0] == country
            and (
                (shape == "other_state" and t[1] != state)
                or (shape == "same_state_other_city" and t[1] == state and t[2] != city)
                or (
                    shape == "same_city_other_street"
                    and t[1:3] == (state, city)
                    and t[3] != zip_code
                )
            )
        ]

    def supports(self, home, shapes):
        return all(self.candidates(home, shape) for shape in shapes if shape != "profile")

    def alternate(self, home, shape, rng):
        country, state, city, zip_code = rng.choice(self.candidates(home, shape))
        if self.shapes is not None:
            return {
                "address1": f"{self.shapes.street_number(rng)} {rng.choice(self.streets)}",
                "address2": self.shapes.renumber(rng.choice(self.suites), rng)
                if self.suites
                else "",
                "city": city,
                "country": country,
                "state": state,
                "zip": zip_code,
            }
        return {
            "address1": f"{rng.randint(1, 9999)} {rng.choice(self.streets or ['Main Street'])}",
            "address2": rng.choice(self.suites) if self.suites else "",
            "city": city,
            "country": country,
            "state": state,
            "zip": zip_code,
        }


class PopulationGeography:
    """Addresses for a population larger than the seed, from a reviewed vocabulary.

    States keep the seed's mix, because each new customer's state comes from a sampled seed
    customer. Within a state, ``seed_city_share`` of customers live in the seed's cities, in
    the seed's mix, and the rest in the state's other cities by population; with
    ``seed_city_share=None`` every city is weighted by its population. With the seed's
    placeholder identities, ZIP codes are drawn evenly from the city's real ZIP codes, or join
    a city prefix with two random digits as the seed's do when the vocabulary lists none, and
    street names follow the seed's suffix mix.

    With real-world identities, ZIP codes are the city's residential ZIP codes weighted by
    residents, the largest cities use their own real streets and other cities common street
    words with the US mix of street types, numbered streets and directionals. House number
    lengths and the share of addresses with a unit line follow the city. No street name
    exceeds ``max_street_share`` of its pool.
    """

    def __init__(
        self,
        reference,
        vocabulary,
        shapes,
        max_street_share=0.01,
        seed_city_share=0.45,
        identities=None,
    ):
        self.shapes = shapes
        self.identities = identities
        homes = [u["address"] for u in reference["users"].values()]
        addresses = homes + [o["address"] for o in reference["orders"].values()]
        self.home_states = [a["state"] for a in homes]
        self.country = mode((a["country"] for a in addresses), "USA")
        self.cities = {}
        # Real ZIP codes per city when the vocabulary lists them; a city without any is
        # left out, unless the seed has it.
        self.zips, self.profiles = {}, {}
        seed_places = {(a["state"], a["city"]) for a in addresses}
        for state, cities in vocabulary["states"].items():
            for city, entry in cities.items():
                if "zip_codes" in entry:
                    if not entry["zip_codes"] and (state, city) not in seed_places:
                        continue
                    # Real-world identities weight ZIP codes by residents. Placeholder
                    # identities draw them evenly, which keeps ZIP sharing near the seed's.
                    residents = (entry.get("zip_residents") or {}) if identities else {}
                    self.zips[(state, city)] = (
                        list(entry["zip_codes"]),
                        [residents.get(z, 1) for z in entry["zip_codes"]],
                    )
                self.profiles[(state, city)] = {
                    key: entry[key]
                    for key in ("house_number_digits", "house_number_max", "unit_share", "streets")
                    if entry.get(key)
                }
                self.cities.setdefault(state, {})[city] = (
                    list(entry["zip_prefixes"]),
                    entry["population"],
                )
        if identities is None:
            for a in addresses:
                prefixes, _ = self.cities.setdefault(a["state"], {}).setdefault(a["city"], ([], 1))
                if a["zip"][:3] not in prefixes:
                    prefixes.append(a["zip"][:3])
        self.state_weights = Counter(a["state"] for a in addresses)
        seed_cities = Counter((a["state"], a["city"]) for a in homes)
        self.city_weights = {}
        for state, cities in self.cities.items():
            if seed_city_share is None:
                weights, shares = [{c: cities[c][1] for c in cities}], (1,)
            else:
                # Seed cities keep the seed's mix; other cities are weighted by population.
                weights = [
                    {c: seed_cities[(state, c)] for c in cities if (state, c) in seed_cities},
                    {c: cities[c][1] for c in cities if (state, c) not in seed_cities},
                ]
                shares = (seed_city_share, 1 - seed_city_share) if all(weights) else (1, 1)
            for group, share in zip(weights, shares):
                total = sum(group.values())
                for c, weight in group.items():
                    self.city_weights[(state, c)] = share * weight / total
        self.streets = list(vocabulary["streets"])
        self.street_mix = vocabulary.get("street_mix") if identities is not None else None
        if self.street_mix is None:
            seed_streets = [
                a["address1"].split(" ", 1)[1] for a in addresses if " " in a["address1"]
            ]
            weights = share_matched_weights(self.streets, seed_streets, street_suffix)
        else:
            weights = target_share_weights(self.streets, self.street_mix["types"], street_suffix)
            numbers = range(1, 101)
            self.numbered = Counter()
            for street_type, share in self.street_mix["numbered_types"].items():
                for n in numbers:
                    self.numbered[f"{ordinal(n)} {street_type}"] += share / n
        self.street_weights = capped(weights, max_street_share)
        self.suites = sorted({a["address2"] for a in addresses})
        self.used = {self.key(a) for a in addresses}

    @staticmethod
    def key(address):
        return (address["address1"], address["address2"], address["city"], address["zip"])

    def place(self, state, rng, exclude_city=None):
        cities = [c for c in self.cities.get(state, {}) if c != exclude_city]
        if not cities:
            return None
        city = rng.choices(cities, [self.city_weights[(state, c)] for c in cities])[0]
        return city, self.zip_code(state, city, rng)

    def zip_code(self, state, city, rng):
        if self.zips.get((state, city)):
            zips, weights = self.zips[(state, city)]
            return rng.choices(zips, weights)[0]
        return rng.choice(self.cities[state][city][0]) + f"{rng.randrange(100):02d}"

    def street(self, rng, state=None, city=None):
        if self.street_mix is None:
            return rng.choices(self.streets, self.street_weights)[0]
        own = self.profiles.get((state, city), {}).get("streets")
        if own:
            return rng.choice(own)
        mix = self.street_mix
        if rng.random() < mix["numbered_share"]:
            name = rng.choices(list(self.numbered), list(self.numbered.values()))[0]
        else:
            name = rng.choices(self.streets, self.street_weights)[0]
        if name != "Broadway" and rng.random() < mix["directional_share"]:
            name = f"{rng.choice(mix['directions'])} {name}"
        return name

    def address(self, state, city, zip_code, rng):
        """A new address; with real-world identities, no two addresses are the same."""
        profile = self.profiles.get((state, city), {})
        for _ in range(1000):
            if self.identities is None:
                number = self.shapes.street_number(rng)
                unit = self.shapes.renumber(rng.choice(self.suites), rng)
            else:
                number = self.identities.house_number(
                    rng,
                    digits=profile.get("house_number_digits"),
                    maximum=profile.get("house_number_max"),
                )
                unit = self.identities.address2(rng, unit_share=profile.get("unit_share"))
            address = {
                "address1": f"{number} {self.street(rng, state, city)}",
                "address2": unit,
                "city": city,
                "country": self.country,
                "state": state,
                "zip": zip_code,
            }
            if self.identities is None or self.key(address) not in self.used:
                self.used.add(self.key(address))
                return address
        raise ValueError("Cannot allocate a new address within the retry budget")

    def home(self, rng):
        state = rng.choice(self.home_states)
        city, zip_code = self.place(state, rng)
        return self.address(state, city, zip_code, rng)

    def zip_choices(self, state, city):
        if self.zips.get((state, city)):
            return len(self.zips[(state, city)][0])
        return 100 * len(self.cities[state][city][0])

    def supports(self, home, shapes):
        """Whether every alternate address shape in ``shapes`` exists for this home: another
        city in the state, and for another street in the same city, another ZIP code."""
        state, city = home["state"], home["city"]
        return ("same_state_other_city" not in shapes or len(self.cities[state]) > 1) and (
            "same_city_other_street" not in shapes or self.zip_choices(state, city) > 1
        )

    def alternate(self, home, shape, rng):
        state, city = home["state"], home["city"]
        if shape == "other_state":
            states = [s for s in self.state_weights if s != state]
            state = rng.choices(states, [self.state_weights[s] for s in states])[0]
            city, zip_code = self.place(state, rng)
        elif shape == "same_state_other_city":
            city, zip_code = self.place(state, rng, exclude_city=city)
        else:
            for _ in range(1000):
                zip_code = self.zip_code(state, city, rng)
                if zip_code != home["zip"]:
                    break
            else:
                raise ValueError(f"{city}, {state} has no second ZIP code")
        return self.address(state, city, zip_code, rng)


VOCABULARIES = {
    "identity": "recipes/retail-identity-vocabulary.json",
    "geography": "recipes/retail-geography-vocabulary.json",
}


def reviewed_vocabulary(kind):
    """The committed, reviewed vocabulary; generation refuses an unreviewed draft."""
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / VOCABULARIES[kind]
    vocabulary = json.loads(path.read_text())
    if not vocabulary.get("reviewed"):
        raise ValueError(f"Review {path.name} before generating with it")
    return vocabulary


def street_suffix(street):
    return street.rsplit(" ", 1)[-1] if " " in street else ""


def share_matched_weights(values, seed_values, key):
    """Weights that give sampled values the seed's distribution of ``key`` (add-half)."""
    seed_keys = Counter(key(value) for value in seed_values)
    vocabulary_keys = Counter(key(value) for value in values)
    return [
        (seed_keys[key(value)] + 0.5) / len(seed_values) / vocabulary_keys[key(value)]
        for value in values
    ]


def target_share_weights(values, shares, key):
    """Weights that give sampled values the target distribution of ``key``; values whose key
    has no target share get a small one."""
    counts = Counter(key(value) for value in values)
    floor = 0.5 / len(values)
    return [(shares.get(key(value), 0) + floor) / counts[key(value)] for value in values]


def ordinal(n):
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def capped(weights, share):
    """Rescale weights so no single value exceeds ``share`` of the total."""
    if share * len(weights) < 1:
        raise ValueError("Too few values to cap each at the requested share")
    total = sum(weights)
    shares = [w / total for w in weights]
    fixed = [False] * len(shares)
    while True:
        over = [not f and s > share for s, f in zip(shares, fixed)]
        if not any(over):
            return shares
        fixed = [f or o for f, o in zip(fixed, over)]
        free = sum(s for s, f in zip(shares, fixed) if not f)
        scale = (1 - share * sum(fixed)) / free
        shares = [share if f else s * scale for s, f in zip(shares, fixed)]


def basket(choices, products, size, rng, repeat_rate=0.0):
    """Catalog variants weighted by the seed's product mix, without replacement. At
    ``repeat_rate`` one item of a multi-item basket appears twice, as in a few seed orders.
    Sampling without replacement avoids an unbounded loop when popular variants dominate
    the source product mix."""
    repeat = repeat_rate > 0 and size > 1 and rng.random() < repeat_rate
    choices = choices.copy()
    items = []
    for _ in range(size - repeat):
        selected = rng.choices(range(len(choices)), weights=[v[2] for v in choices], k=1)[0]
        product_id, variant, _ = choices.pop(selected)
        items.append(
            {
                "name": products[product_id]["name"],
                "product_id": product_id,
                "item_id": variant["item_id"],
                "price": variant["price"],
                "options": copy.deepcopy(variant["options"]),
            }
        )
    if repeat:
        items.insert(rng.randrange(len(items) + 1), copy.deepcopy(rng.choice(items)))
    return items


def generation_method(style, realistic, geography):
    """What the build does, stated from the settings it actually used."""
    if style == "seed":
        parts = [
            (
                "Customer histories sampled from distributions fitted to the seed: wallets, "
                "order counts and per-order status, basket size, shipping-address shape, "
                "transactions and fulfillment, with each order paid by any of the customer's "
                "methods."
            ),
            "Gift card balances drawn from the seed's whole-dollar balances within its range.",
            "New catalog baskets, repeating an item at the seed's rate.",
            (
                "System identifiers follow the seed's formats; new records follow the seed's "
                "key order and are spread through the tables at random."
            ),
        ]
    else:
        parts = [
            (
                "Whole seed customer histories as templates in shuffled full cycles: "
                "payment-method structure, and per order the status, basket size, payment "
                "method, transaction pattern, fulfillment presence and shipping-address shape."
            ),
            "New catalog baskets, names, emails, street addresses and identifiers.",
        ]
    if realistic is not None:
        parts.append(
            "Real-world identities from the reviewed vocabulary: heritage- and "
            "birth-decade-coherent names, emails at real providers with regional providers "
            "by state, and addresses with residential ZIP codes weighted by residents, city "
            "street lists or the US street-type mix, and city house number and unit mixes."
        )
    elif isinstance(geography, PopulationGeography):
        parts.append("Addresses from the reviewed city and street vocabulary.")
    else:
        parts.append("Alternate shipping addresses reuse seed geographic tuples.")
    parts.append(
        "Processed and delivered orders with three or more items split into two shipments "
        "at the declared rate."
    )
    return " ".join(parts)


def identity_policy(style, realistic):
    if realistic is not None:
        vocabulary = realistic.vocabulary
        return {
            "source": "reviewed real-world vocabulary",
            "version": vocabulary.get("version", 1),
            "email_domains": len(vocabulary["email_domains"]),
            "regional_email_domains": sorted(vocabulary.get("email_domain_regions", {})),
            "email_patterns": len(vocabulary["email_patterns"]),
            "email_handle_words": len(vocabulary.get("email_handles", ())),
            "nicknamed_first_names": len(vocabulary.get("nicknames", {})),
            "heritage_groups": sorted(vocabulary.get("groups", {})),
            "birth_decades": sorted(vocabulary.get("birth_decades", {})),
            "full_names": "May repeat as real names do; never a seed customer's, and name plus ZIP code stays unique for the tau2 lookup tool.",
            "emails": "Unique across seed and generated customers. Synthetic data only; no email is sent.",
        }
    if style == "seed":
        return {
            "source": "seed placeholders",
            "email_domain": "the seed's",
            "full_names": "May repeat as in the seed; name plus ZIP code stays unique.",
        }
    return {
        "domains": list(DOMAINS),
        "formats": list(FORMATS),
        "numeric_suffix_probability": 0.35,
        "coverage": "Balanced domain and format coverage, not real-world frequency estimates. Synthetic addresses are data only; no email is sent.",
    }


def generate_retail(
    original,
    user_keys,
    seed=0,
    *,
    payment_sources=None,
    name_vocabulary=None,
    geography_vocabulary=None,
    identity_vocabulary=None,
    seed_city_share=0.45,
    unique_baskets=True,
    reference=None,
    split_shipment_rate=0.2,
    style="varied",
    repeated_items=False,
):
    """Add customers modeled on whole seed customer histories, preserving every record.

    ``original`` is the current state: its records are preserved and its identifiers,
    names and emails are never reused. ``reference`` is the immutable seed that supplies
    customer-history templates and defaults to ``original``. Each generated customer copies
    one template's payment-method structure and, per order, its status, basket size,
    payment method, transaction pattern, fulfillment presence and shipping-address shape.
    Baskets, names, emails, addresses and identifiers are new. In varied style templates
    are drawn in shuffled full cycles, so every complete cycle reproduces seed frequencies
    exactly. In seed style each customer's wallet, order count and each order's shape are
    drawn from distributions fitted to the seed, so no customer clones a seed history, and
    new orders are spread through the table in a random global order as in the seed.

    ``style="varied"`` gives every customer a distinct full name and a balanced mix of
    email providers and formats, and baskets use available variants only. ``style="seed"``
    makes records look like the seed's: user IDs, emails, order, payment and tracking IDs,
    and street and suite numbers follow the formats measured on the seed; full names may
    repeat and name lengths follow the seed's; and baskets draw from every catalog variant,
    as seed orders do, including variants now marked unavailable.
    Name, ZIP code combinations stay unique so the tau2 lookup tool stays unambiguous.
    With ``identity_vocabulary``, a seed-style build keeps the seed's system identifiers and
    business records but gives customers real-world identities instead of the seed's
    placeholders: frequency-weighted full names that agree on heritage and birth cohort and
    repeat as often as real ones, unique emails at real providers in real formats, real
    house numbers and second address lines for the city, and unique addresses.
    ``repeated_items`` lets a seed-style basket list one item twice at the seed's rate; it
    is off by default because the seed-policy audit rejects such baskets.
    In seed mode ``user_keys`` only sets how many customers to add.
    """
    if style not in ("varied", "seed"):
        raise ValueError("style must be varied or seed")
    reference = original if reference is None else reference
    if not user_keys:
        raise ValueError("Request at least one generated customer")
    if len(set(user_keys)) != len(user_keys) or set(user_keys) & original["users"].keys():
        raise ValueError("Generated user keys must be new and unique")
    if not 0 <= split_shipment_rate <= 1:
        raise ValueError("Split shipment rate must be between zero and one")
    if style == "seed":
        # New seed-style builds default to the reviewed real-world vocabularies. Pass False
        # to reproduce an earlier release that copied the seed's placeholder identities.
        if geography_vocabulary is None:
            geography_vocabulary = reviewed_vocabulary("geography")
        if identity_vocabulary is None:
            identity_vocabulary = reviewed_vocabulary("identity")
    geography_vocabulary = geography_vocabulary or None
    identity_vocabulary = identity_vocabulary or None
    if identity_vocabulary is not None and (style != "seed" or geography_vocabulary is None):
        raise ValueError("Real-world identities need seed style and a geography vocabulary")
    rng = random.Random(seed)
    seed_shapes = SeedShapes(reference) if style == "seed" else None
    # Real customers share full names as often as independent draws from the population
    # would; name, ZIP code and email stay unique.
    realistic = (
        RealisticIdentities(identity_vocabulary, original["users"].values(), unique_names=False)
        if identity_vocabulary is not None
        else None
    )
    identifiers = Identifiers(original, seed_shapes, rng)
    expanded = copy.deepcopy(original)
    profiles = list(original["users"].values())
    templates = list(reference["users"].values())
    if not templates:
        raise ValueError("The reference seed has no customers")
    linked = [oid for user in templates for oid in user["orders"]]
    sizes = [len(o["items"]) for o in reference["orders"].values()]
    if (
        not sizes
        or min(sizes) < 1
        or sorted(linked) != sorted(reference["orders"])
        or any(
            oid not in reference["users"].get(order["user_id"], {}).get("orders", [])
            for oid, order in reference["orders"].items()
        )
    ):
        raise ValueError("Source orders must be nonempty and linked exactly once to their users")
    for user in templates:
        for oid in user["orders"]:
            order = reference["orders"][oid]
            pattern = [t["transaction_type"] for t in order["payment_history"]]
            if pattern not in (["payment"], ["payment", "refund"]):
                raise ValueError(f"Unsupported template payment history in {oid}")
            if order.get("cancel_reason") not in (None, *CANCEL_REASONS):
                raise ValueError(f"Unsupported template cancellation reason in {oid}")
    template_deck = Deck(templates, rng)
    home_deck = Deck([u["address"] for u in templates], rng)
    geography = (
        PopulationGeography(
            reference,
            geography_vocabulary,
            seed_shapes,
            seed_city_share=seed_city_share,
            identities=realistic,
        )
        if style == "seed" and geography_vocabulary is not None
        else Geography(reference, seed_shapes)
    )
    first_names = sorted({u["name"]["first_name"] for u in profiles})
    last_names = sorted({u["name"]["last_name"] for u in profiles})
    if name_vocabulary is not None:
        first_names = sorted(set(name_vocabulary["first_names"]))
        last_names = sorted(set(name_vocabulary["last_names"]))
        if not first_names or not last_names:
            raise ValueError("Explicit name vocabulary must contain first and last names")
    used_names = {(token(u["name"]["first_name"]), token(u["name"]["last_name"])) for u in profiles}
    name_weights = (
        {
            field: length_matched_weights(
                names, [u["name"][field] for u in reference["users"].values()]
            )
            for field, names in (("first_name", first_names), ("last_name", last_names))
        }
        if style == "seed"
        else None
    )
    capacity = len({token(name) for name in first_names}) * len(
        {token(name) for name in last_names}
    ) - len(used_names)
    if style == "varied" and capacity < len(user_keys):
        raise ValueError(
            "Seed name vocabulary cannot supply enough novel full names; use model generation"
        )
    payment_templates = [
        p
        for u in templates
        for p in u["payment_methods"].values()
        if payment_sources is None or p["source"] in payment_sources
    ]
    if not payment_templates:
        raise ValueError("No source payment methods match the requested payment sources")
    identities = {
        (u["name"]["first_name"], u["name"]["last_name"], u["address"]["zip"]) for u in profiles
    }
    emails = {u["email"].casefold() for u in profiles}
    if style == "varied":
        # Balanced coverage is a presentation corpus choice, not a population estimate.
        domains = [DOMAINS[i % len(DOMAINS)] for i in range(len(user_keys))]
        formats = [FORMATS[i % len(FORMATS)] for i in range(len(user_keys))]
        rng.shuffle(domains)
        rng.shuffle(formats)
    product_weights = Counter(
        item["product_id"] for order in reference["orders"].values() for item in order["items"]
    )
    variants = {
        key: [v for v in product["variants"].values() if v["available"] or style == "seed"]
        for key, product in original["products"].items()
    }
    product_ids = [key for key in product_weights if variants.get(key)]
    if not product_ids:
        raise ValueError("Catalog has no available variants")
    if max(sizes) > len({v["item_id"] for key in product_ids for v in variants[key]}):
        raise ValueError(
            "Catalog has too few distinct available variants for the basket-size quotas"
        )
    catalog_choices = [
        (key, variant, product_weights[key] / len(variants[key]))
        for key in product_ids
        for variant in variants[key]
    ]
    seen_baskets = {basket_signature(order) for order in original["orders"].values()}
    history_model = HistoryModel(reference) if style == "seed" else None
    manifest = {
        "version": 7,
        "unique_baskets": unique_baskets,
        "explicit_name_vocabulary": name_vocabulary is not None,
        "payment_sources": list(payment_sources) if payment_sources is not None else None,
        "reference_customers": len(templates),
        "reference_orders": len(reference["orders"]),
        "history_sampling": "fitted seed distributions"
        if style == "seed"
        else "whole seed histories in shuffled full cycles",
        "complete_template_cycles": 0 if style == "seed" else len(user_keys) // len(templates),
        "partial_template_cycle_customers": 0
        if style == "seed"
        else len(user_keys) % len(templates),
        "geography": "reviewed vocabulary"
        if isinstance(geography, PopulationGeography)
        else "seed tuples",
        "split_shipment_rate": split_shipment_rate,
        "style": style,
        "full_names_unique_across_seed_and_generated": style == "varied",
        "identities": "reviewed real-world vocabulary"
        if realistic is not None
        else "seed placeholders"
        if style == "seed"
        else "balanced presentation mix",
        "seed": seed,
        "method": generation_method(style, realistic, geography),
        "identity_policy": identity_policy(style, realistic),
        "opening_gift_balances": {},
        "rejected_baskets": 0,
    }
    if history_model is not None:
        manifest["history_model"] = history_model.summary()
        manifest["repeated_items"] = repeated_items
        manifest["seed_city_share"] = seed_city_share
    histories = {}
    for index, key in enumerate(user_keys):
        if style == "seed":
            # Each part of the history is drawn from its own fitted seed distribution.
            wallet, plan = history_model.history(rng)
        else:
            template = template_deck.draw()
            wallet = list(template["payment_methods"].values())
            plan = [
                order_skeleton(
                    reference["orders"][oid],
                    template["address"],
                    reference["orders"][oid]["payment_history"][0]["payment_method_id"],
                )
                for oid in template["orders"]
            ]
        shapes = {step["shape"] for step in plan}
        if isinstance(geography, PopulationGeography):
            home = geography.home(rng)
            while not geography.supports(home, shapes):
                home = geography.home(rng)
        else:
            home = home_deck.draw(
                lambda address, needed=shapes: geography.supports(address, needed)
            )
        user = {"user_id": key} if style == "seed" else copy.deepcopy(template)
        user["orders"] = []
        if "user_id" in user:
            user["user_id"] = key
        birth_year = None
        for _ in range(1000):
            if realistic is not None:
                name = realistic.name(rng)
                birth_year = name.pop("birth_year", None)
            elif name_weights is None:
                name = {"first_name": rng.choice(first_names), "last_name": rng.choice(last_names)}
            else:
                name = {
                    "first_name": rng.choices(first_names, name_weights["first_name"])[0],
                    "last_name": rng.choices(last_names, name_weights["last_name"])[0],
                }
            address = copy.deepcopy(home)
            identity_key = (name["first_name"], name["last_name"], address["zip"])
            full_name = (token(name["first_name"]), token(name["last_name"]))
            if identity_key not in identities and (style == "seed" or full_name not in used_names):
                identities.add(identity_key)
                used_names.add(full_name)
                break
        else:
            raise ValueError("Cannot allocate an unambiguous customer style")
        street = address["address1"].split(" ", 1)
        if style == "seed":
            if realistic is None:
                if len(street) == 2:
                    address["address1"] = f"{seed_shapes.street_number(rng)} {street[1]}"
                address["address2"] = seed_shapes.renumber(address["address2"], rng)
            first, last = token(name["first_name"]), token(name["last_name"])
            while True:
                key = f"{first}_{last}_{random_digits(rng, seed_shapes.user_id_digits)}"
                if key not in identifiers.used:
                    identifiers.used.add(key)
                    break
            user["user_id"] = key
            if realistic is not None:
                email = realistic.email(
                    {**name, "birth_year": birth_year}, rng, state=address["state"]
                )
            else:
                while True:
                    email = f"{first}.{last}{random_digits(rng, seed_shapes.email_digits)}@{seed_shapes.email_domain}"
                    if email.casefold() not in emails:
                        emails.add(email.casefold())
                        break
            user.update(name=name, address=address, email=email)
        else:
            if len(street) == 2:
                address["address1"] = f"{rng.randint(1, 9999)} {street[1]}"
            user.update(name=name, address=address)
            user["email"] = varied_email(name, domains[index], formats[index], emails, rng)
        payments, method_map = {}, {}

        def new_payment(template_payment, payments=payments):
            payment = copy.deepcopy(template_payment)
            payment_id = identifiers.new(payment["source"])
            payment["id"] = payment_id
            if payment["source"] == "credit_card":
                # Seed card numbers end in four digits that never start with zero.
                payment["last_four"] = (
                    random_digits(rng, 4) if style == "seed" else f"{rng.randrange(10000):04d}"
                )
            if payment["source"] == "gift_card" and history_model is not None:
                payment["balance"] = amount(history_model.gift_balance(rng))
            payments[payment_id] = payment
            return payment_id

        for payment in wallet:
            if payment_sources is not None and payment["source"] not in payment_sources:
                continue
            method_map[payment["id"]] = new_payment(payment)
        if not payments:
            new_payment(rng.choice(payment_templates))
        substitute = next(iter(payments))
        user["payment_methods"] = payments
        net_gift_spend = Counter()
        for step in plan:
            status, size, shape = step["status"], step["size"], step["shape"]
            ship_to = (
                copy.deepcopy(address)
                if shape == "profile"
                else geography.alternate(address, shape, rng)
            )
            # Both styles pay with the plan's method; a seed-style plan picked it from the
            # wallet with equal chance.
            payment_id = method_map.get(step["method"], substitute)
            for _ in range(5000):
                items = basket(
                    catalog_choices,
                    original["products"],
                    size,
                    rng,
                    history_model.repeat_item_rate
                    if history_model is not None and repeated_items
                    else 0,
                )
                order = {
                    "order_id": identifiers.new("order"),
                    "user_id": key,
                    "address": ship_to,
                    "items": items,
                    "status": status,
                    "fulfillments": [],
                    "payment_history": [],
                }
                signature = basket_signature(order)
                if not unique_baskets or signature not in seen_baskets:
                    seen_baskets.add(signature)
                    break
                manifest["rejected_baskets"] += 1
            else:
                raise ValueError("Cannot generate a novel basket within the retry budget")
            total = sum(cents(item["price"]) for item in items)
            for transaction_type in step["transactions"]:
                order["payment_history"].append(
                    {
                        "transaction_type": transaction_type,
                        "amount": amount(total),
                        "payment_method_id": payment_id,
                    }
                )
                if payments[payment_id]["source"] == "gift_card":
                    net_gift_spend[payment_id] += total * (
                        1 if transaction_type == "payment" else -1
                    )
            if step["cancel_reason"] is not None:
                order["cancel_reason"] = step["cancel_reason"]
            if step["fulfilled"]:
                ids = [item["item_id"] for item in items]
                split = (
                    rng.randint(1, len(ids) - 1)
                    if status in SHIPPED and len(ids) > 2 and rng.random() < split_shipment_rate
                    else len(ids)
                )
                for shipment_items in (ids[:split], ids[split:]):
                    if shipment_items:
                        order["fulfillments"].append(
                            {
                                "tracking_id": [identifiers.new("tracking")],
                                "item_ids": shipment_items,
                            }
                        )
            expanded["orders"][order["order_id"]] = order
            user["orders"].append(order["order_id"])
        for payment_id, payment in payments.items():
            if payment["source"] == "gift_card":
                if history_model is not None:
                    # The balance is the card's current balance, independent of the order
                    # history as in the seed; the opening value is what was loaded in all.
                    opening = cents(payment["balance"]) + net_gift_spend[payment_id]
                    manifest["opening_gift_balances"][f"{key}/{payment_id}"] = amount(opening)
                    continue
                spent, peak_spend = 0, 0
                for oid in user["orders"]:
                    for transaction in expanded["orders"][oid]["payment_history"]:
                        if transaction["payment_method_id"] == payment_id:
                            spent += cents(transaction["amount"]) * (
                                1 if transaction["transaction_type"] == "payment" else -1
                            )
                            peak_spend = max(peak_spend, spent)
                opening = max(peak_spend, cents(payment["balance"]) + net_gift_spend[payment_id])
                manifest["opening_gift_balances"][f"{key}/{payment_id}"] = amount(opening)
                payment["balance"] = amount(opening - net_gift_spend[payment_id])
        expanded["users"][key] = user
        histories[key] = user["orders"]
    if style == "seed":
        # New records follow the seed's key order and are spread through the tables at
        # random, so neither a record's position nor its neighbours give it away.
        orders = seed_key_order(reference)
        new_users = [k for k in expanded["users"] if k not in original["users"]]
        new_orders = shuffled_histories(histories, rng)
        expanded["users"] = {
            k: expanded["users"][k]
            if k in original["users"]
            else conform_keys(expanded["users"][k], orders, ("users", "*"))
            for k in interleave(list(original["users"]), new_users, rng)
        }
        expanded["orders"] = {
            k: expanded["orders"][k]
            if k in original["orders"]
            else conform_keys(expanded["orders"][k], orders, ("orders", "*"))
            for k in interleave(list(original["orders"]), new_orders, rng)
        }
    manifest["validation"] = validate_generated(original, expanded, manifest)
    if manifest["validation"]["errors"]:
        raise ValueError(
            "Generated retail validation failed: " + json.dumps(manifest["validation"]["errors"])
        )
    quality = quality_report(original, expanded)
    failures = []
    if quality["preservation_rate"] != 1:
        failures.append("Original records changed")
    if quality["relationship_violation_totals"]["expanded"]:
        failures.append("Invalid references")
    if (
        quality["tracking"]["expanded"]["identifiers_shared_across_orders"]
        != quality["tracking"]["original"]["identifiers_shared_across_orders"]
    ):
        failures.append("New tracking collisions")
    if unique_baskets and (
        quality["novel_basket_rate"] != 1 or quality["duplicate_basket_rate"] != 0
    ):
        failures.append("Baskets are not new and unique")
    seed_status = Counter(o["status"] for o in reference["orders"].values())
    added_status = Counter(
        o["status"] for k, o in expanded["orders"].items() if k not in original["orders"]
    )
    status_tvd = (
        sum(
            abs(seed_status[s] / seed_status.total() - added_status[s] / added_status.total())
            for s in seed_status.keys() | added_status.keys()
        )
        / 2
    )
    manifest["status_total_variation_distance_from_reference"] = status_tvd
    # Sampled templates leave the status mix within sampling noise of the seed's, not
    # exact. Customers are the sampled unit, so the bound uses the customer count.
    status_bound = sampling_tvd_bound(
        [c / seed_status.total() for c in seed_status.values()], len(user_keys)
    )
    if style == "seed":
        if status_tvd > status_bound:
            failures.append("Status mix drifted beyond sampling noise")
    elif not manifest["partial_template_cycle_customers"] and status_tvd > 1e-12:
        failures.append("Status quota mismatch")
    if quality["product_total_variation_distance"] > 0.1:
        failures.append("Product mix shifted by more than 10% TVD")
    diversity = quality["customer_diversity"]["generated"]
    if style == "varied":
        if diversity["email_domain_count"] < min(len(DOMAINS), len(user_keys)):
            failures.append("Email domain coverage incomplete")
        if diversity["email_format_count"] < min(len(FORMATS), len(user_keys)):
            failures.append("Email format coverage incomplete")
    else:
        mismatched = seed_format_mismatches(reference, expanded, original)
        if realistic is not None:
            # Personal fields follow the real-world vocabulary instead of the seed's
            # placeholders; system identifiers still follow the seed's formats.
            manifest["personal_formats_not_in_seed"] = {
                k: len(mismatched.pop(k)) for k in PERSONAL_FORMATS
            }
        manifest["seed_format_mismatches"] = mismatched
        if any(mismatched.values()):
            failures.append("Generated identifiers do not match the seed formats")
    if diversity["invalid_emails"] or diversity["duplicate_emails"]:
        failures.append("Invalid or repeated generated emails")
    if (
        quality["duplicate_email_values"]["expanded"]
        != quality["duplicate_email_values"]["original"]
    ):
        failures.append("New email collisions with seed records")
    if failures:
        raise ValueError("Retail quality gates failed: " + ", ".join(failures))
    manifest["quality_gates"] = {
        "passed": True,
        "novel_baskets_required": 1.0 if unique_baskets else None,
        "duplicate_baskets_allowed": 0 if unique_baskets else None,
        "product_mix_max_tvd": 0.1,
        "status_mix_tvd": round(status_bound, 6)
        if style == "seed"
        else None
        if manifest["partial_template_cycle_customers"]
        else 0,
        "preserve_all_originals": True,
        "email_domains_required": min(len(DOMAINS), len(user_keys)) if style == "varied" else None,
        "email_formats_required": min(len(FORMATS), len(user_keys)) if style == "varied" else None,
        "seed_formats_required": style == "seed",
        "no_new_email_collisions": True,
    }
    return expanded, manifest


def validate_generated(original, expanded, manifest):
    errors = Counter()
    seen_tracking = {
        value
        for order in original["orders"].values()
        for shipment in order.get("fulfillments", [])
        for value in shipment.get("tracking_id", [])
    }
    orders = {k: o for k, o in expanded["orders"].items() if k not in original["orders"]}
    for key, order in orders.items():
        for shipment in order["fulfillments"]:
            for value in shipment["tracking_id"]:
                errors["tracking_reuse"] += value in seen_tracking
                seen_tracking.add(value)
        total = sum(cents(item["price"]) for item in order["items"])
        paid = sum(
            cents(p["amount"])
            for p in order["payment_history"]
            if p["transaction_type"] == "payment"
        )
        refunds = sum(
            cents(p["amount"])
            for p in order["payment_history"]
            if p["transaction_type"] == "refund"
        )
        errors["payment_total"] += paid != total
        errors["refund_total"] += refunds != (total if order["status"] == "cancelled" else 0)
        paid_by_method, refunded_by_method = Counter(), Counter()
        for transaction in order["payment_history"]:
            errors["invalid_transaction"] += (
                transaction["transaction_type"] not in {"payment", "refund"}
                or cents(transaction["amount"]) < 0
            )
            if transaction["transaction_type"] == "payment":
                paid_by_method[transaction["payment_method_id"]] += cents(transaction["amount"])
            elif transaction["transaction_type"] == "refund":
                refunded_by_method[transaction["payment_method_id"]] += cents(transaction["amount"])
        errors["refund_routing"] += (
            order["status"] == "cancelled" and paid_by_method != refunded_by_method
        )
        # The seed records cancellations without a reason; a recorded reason must be valid.
        errors["cancelled_reason"] += order.get("cancel_reason") not in (None, *CANCEL_REASONS) or (
            order.get("cancel_reason") is not None and order["status"] != "cancelled"
        )
        shipped = [item for shipment in order["fulfillments"] for item in shipment["item_ids"]]
        complete = Counter(item["item_id"] for item in order["items"])
        # Shipped orders cover every item once. Seed cancellations may retain their one
        # complete fulfillment record; pending orders have none.
        allowed = (
            [complete]
            if order["status"] in SHIPPED
            else [Counter(), complete]
            if order["status"] == "cancelled"
            else [Counter()]
        )
        errors["shipment_coverage"] += Counter(shipped) not in allowed
        errors["shipment_split"] += (
            order["status"] == "cancelled" and len(order["fulfillments"]) > 1
        )
        user = expanded["users"].get(order["user_id"], {})
        home = user.get("address", {})
        address = order["address"]
        errors["shipping_address"] += (
            set(address) != set(home)
            or any(
                not str(address.get(k, "")).strip() for k in ("address1", "city", "state", "zip")
            )
            or address.get("country") != home.get("country")
        )
        for item in order["items"]:
            variant = expanded["products"][item["product_id"]]["variants"][item["item_id"]]
            errors["catalog_mismatch"] += (
                item["options"] != variant["options"]
                or cents(item["price"]) != cents(variant["price"])
                or (not variant["available"] and manifest.get("style") != "seed")
                or item["name"] != expanded["products"][item["product_id"]]["name"]
            )
    for key, user in expanded["users"].items():
        if key in original["users"]:
            continue
        for payment_id, payment in user["payment_methods"].items():
            if payment["source"] != "gift_card":
                continue
            opening = manifest["opening_gift_balances"].get(f"{key}/{payment_id}")
            net = sum(
                cents(p["amount"]) * (1 if p["transaction_type"] == "payment" else -1)
                for oid in user["orders"]
                for p in orders[oid]["payment_history"]
                if p["payment_method_id"] == payment_id
            )
            errors["gift_card_ledger"] += (
                opening is None
                or cents(opening) - net != cents(payment["balance"])
                or payment["balance"] < 0
            )
            model = manifest.get("history_model", {})
            seed_range = model.get("gift_balance_range")
            if seed_range is not None:
                # Seed style: the balance is the card's current balance, independent of the
                # order history as in the seed, where most gift card orders exceed the
                # card's balance. It must stay within the seed's range, in whole dollars
                # when the seed's are.
                low, high = (cents(v) for v in seed_range)
                errors["gift_card_balance_range"] += not low <= cents(payment["balance"]) <= high
                errors["gift_card_balance_format"] += (
                    model.get("gift_balance_whole_dollars", False)
                    and cents(payment["balance"]) % 100 != 0
                )
            elif opening is not None:
                balance = cents(opening)
                for oid in user["orders"]:
                    for transaction in orders[oid]["payment_history"]:
                        if transaction["payment_method_id"] == payment_id:
                            balance -= cents(transaction["amount"]) * (
                                1 if transaction["transaction_type"] == "payment" else -1
                            )
                            errors["gift_card_overdraft"] += balance < 0
    return {
        "generated_orders_checked": len(orders),
        "errors": {key: value for key, value in errors.items() if value},
    }


def length_matched_weights(names, seed_names):
    """Weights that give sampled names the seed's length distribution (add-half smoothing)."""
    seed_lengths = Counter(len(name) for name in seed_names)
    vocabulary_lengths = Counter(len(name) for name in names)
    return [
        (seed_lengths[len(name)] + 0.5) / len(seed_names) / vocabulary_lengths[len(name)]
        for name in names
    ]


def shape(value):
    """Lexical shape: digits become 9, letter runs become a."""
    return re.sub(r"[A-Za-z]+", "a", re.sub(r"\d", "9", value))


PERSONAL_FORMATS = ("emails", "street_numbers", "suites")


def seed_format_mismatches(reference, expanded, original):
    """Count generated identifiers whose lexical shape never occurs in the seed."""

    def shapes(data, keep):
        users = [u for k, u in data["users"].items() if keep(k)]
        orders = [o for k, o in data["orders"].items() if keep(o["user_id"])]
        return {
            "user_ids": {shape(u["user_id"]) for u in users},
            "emails": {shape(u["email"]) for u in users},
            "order_ids": {shape(o["order_id"]) for o in orders},
            "payment_ids": {shape(p) for u in users for p in u["payment_methods"]},
            "tracking_ids": {
                shape(t) for o in orders for f in o["fulfillments"] for t in f["tracking_id"]
            },
            "street_numbers": {shape(u["address"]["address1"].split(" ", 1)[0]) for u in users}
            | {shape(o["address"]["address1"].split(" ", 1)[0]) for o in orders},
            "suites": {shape(u["address"]["address2"]) for u in users}
            | {shape(o["address"]["address2"]) for o in orders},
        }

    seed = shapes(reference, lambda key: True)
    generated = shapes(expanded, lambda key: key not in original["users"])
    return {field: sorted(generated[field] - seed[field]) for field in seed}
