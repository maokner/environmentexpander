import copy
import itertools
import json
import random
from collections import Counter
from pathlib import Path

import pytest

from expander import blind_judge
from expander.fidelity import (
    PERSONAL_FEATURES,
    auc,
    chi_square_p,
    email_birth_year,
    retail_departures,
    retail_exact_rules,
    retail_fidelity,
    retail_identities,
    retail_population,
)
from expander.retail_generation import (
    capped,
    generate_retail,
    interleave,
    key_orders,
    length_matched_weights,
    share_matched_weights,
    shuffled_histories,
    street_suffix,
)
from expander.retail_identity import RealisticIdentities
from expander.tau_expansion import audit

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "runs/tau2-upstream/data/tau2/domains/retail/db.json"
VOCABULARY = json.loads((ROOT / "recipes/retail-name-vocabulary.json").read_text())
GEOGRAPHY = json.loads((ROOT / "recipes/retail-geography-vocabulary.json").read_text())
IDENTITY = json.loads((ROOT / "recipes/retail-identity-vocabulary.json").read_text())


@pytest.fixture(scope="module")
def seed():
    if not SEED.exists():
        pytest.skip("Pinned tau2 retail seed is required")
    return json.loads(SEED.read_text())


@pytest.fixture(scope="module")
def build(seed):
    expanded, manifest = generate_retail(
        copy.deepcopy(seed),
        [f"k{i}" for i in range(1500)],
        7,
        name_vocabulary={k: VOCABULARY[k] for k in ("first_names", "last_names")},
        geography_vocabulary=GEOGRAPHY,
        # The November 30 placeholder identities, kept reproducible on request.
        identity_vocabulary=False,
        unique_baskets=False,
        reference=seed,
        style="seed",
    )
    additions = {
        "users": {k: v for k, v in expanded["users"].items() if k not in seed["users"]},
        "orders": {k: v for k, v in expanded["orders"].items() if k not in seed["orders"]},
        "products": {},
    }
    return expanded, manifest, additions


def test_seed_style_identifiers_follow_seed_formats_and_lookups_stay_unique(seed, build):
    _, manifest, additions = build
    assert manifest["style"] == "seed"
    assert not any(manifest["seed_format_mismatches"].values())
    users = list(additions["users"].values())
    assert len(users) == 1500
    lookup = Counter(
        (u["name"]["first_name"], u["name"]["last_name"], u["address"]["zip"]) for u in users
    )
    assert max(lookup.values()) == 1
    for key, user in additions["users"].items():
        first, last = user["name"]["first_name"].lower(), user["name"]["last_name"].lower()
        assert key == user["user_id"] and key.startswith(f"{first}_{last}_")
        assert user["email"].startswith(f"{first}.{last}") and user["email"].endswith(
            "@example.com"
        )
        assert "-" not in user["name"]["last_name"]
    # Full names may repeat, as they do in the seed.
    full = Counter((u["name"]["first_name"], u["name"]["last_name"]) for u in users)
    assert len(full) < len(users)


def test_seed_style_baskets_include_unavailable_variants_like_the_seed(seed, build):
    expanded, _, additions = build
    products = expanded["products"]
    items = [i for o in additions["orders"].values() for i in o["items"]]
    unavailable = sum(
        not products[i["product_id"]]["variants"][i["item_id"]]["available"] for i in items
    )
    assert 0.25 < unavailable / len(items) < 0.45
    assert audit(seed, additions, "retail", unique_baskets=False, policy="seed")["passed"]
    pilot = audit(seed, additions, "retail", unique_baskets=False, policy="pilot")
    assert any(e.startswith("Unavailable catalog variant") for e in pilot["errors"])


def test_fidelity_separates_obvious_fakes_but_not_seed_halves(seed, build):
    expanded, _, additions = build
    keys = sorted(seed["users"])

    def subset(selected):
        users = {k: seed["users"][k] for k in selected}
        orders = {o: seed["orders"][o] for u in users.values() for o in u["orders"]}
        return {"users": users, "orders": orders, "products": seed["products"]}

    halves = retail_fidelity(subset(keys[::2]), subset(keys[1::2]), permutations=3)
    assert halves["users"]["passed"] and halves["orders"]["passed"]
    generated = {**additions, "products": expanded["products"]}
    good = retail_fidelity(seed, generated, permutations=3)
    assert good["users"]["passed"] and good["orders"]["passed"]
    fake = copy.deepcopy(generated)
    for user in fake["users"].values():
        user["email"] = user["email"].replace("@example.com", "@gmail.com")
    bad = retail_fidelity(seed, fake, permutations=3)
    assert bad["users"]["auc"] > 0.95 and not bad["users"]["passed"]
    assert bad["users"]["most_revealing_features"][0]["feature"] == "email_domain"


def test_auc_counts_ties_as_half():
    assert auc([1, 2, 3, 4], [0, 0, 1, 1]) == 1
    assert auc([4, 3, 2, 1], [0, 0, 1, 1]) == 0
    assert auc([1, 1, 1, 1], [0, 1, 0, 1]) == 0.5


def test_length_matched_weights_follow_seed_lengths():
    names = ["Al", "Bo", "Cyd", "Dana", "Ezekiel"]
    weights = length_matched_weights(names, ["Li", "Ito", "Ito"])
    share = Counter()
    for name, weight in zip(names, weights):
        share[len(name)] += weight
    assert share[3] > share[2] > share[4]
    assert share[7] == share[4]


def test_blind_judge_scores_each_record_once(monkeypatch):
    real = [({"user_id": f"r{i}"}, []) for i in range(4)]
    fake = [({"user_id": f"g{i}"}, []) for i in range(4)]

    def perfect(prompt, output_model, *args, **kwargs):
        assert kwargs["backend"] == "gateway"
        labels = [line.split(":", 1)[0] for line in prompt.splitlines() if '"user_id":"g' in line]
        return output_model(generated=labels, clues=["ids start with g"])

    monkeypatch.setattr(blind_judge.model_cli, "call", perfect)
    result = blind_judge.judge(real, fake, rounds=2, per_side=4, seed=1)
    assert result["mean_accuracy"] == 1
    monkeypatch.setattr(
        blind_judge.model_cli,
        "call",
        lambda prompt, output_model, *a, **k: output_model(generated=[], clues=[]),
    )
    assert blind_judge.judge(real, fake, rounds=1, per_side=4, seed=1)["mean_accuracy"] == 0.5


def test_seed_style_addresses_come_from_the_reviewed_vocabulary(seed, build):
    _, manifest, additions = build
    assert manifest["geography"] == "reviewed vocabulary"
    assert manifest["history_sampling"] == "fitted seed distributions"
    streets = set(GEOGRAPHY["streets"])
    seed_states = {u["address"]["state"] for u in seed["users"].values()}
    for user in additions["users"].values():
        address = user["address"]
        number, street = address["address1"].split(" ", 1)
        assert street in streets and number.isdigit() and len(address["zip"]) == 5
        # Every city in the reviewed vocabulary lists real ZIP codes.
        assert address["zip"] in GEOGRAPHY["states"][address["state"]][address["city"]]["zip_codes"]
        assert address["state"] in seed_states
    gift = [
        p["balance"]
        for u in additions["users"].values()
        for p in u["payment_methods"].values()
        if p["source"] == "gift_card"
    ]
    assert gift and all(float(b).is_integer() for b in gift)


def test_population_checks_pass_the_build_and_fail_a_tiled_seed_copy(seed, build):
    _, _, additions = build
    assert retail_population(seed, additions, rounds=10)["passed"]
    # Four renamed copies of every seed customer: each record is real, but the population
    # repeats the seed's ZIP codes and counts exactly.
    tiled = {"users": {}, "orders": {}}
    for copy_index in range(4):
        for key, user in seed["users"].items():
            user = copy.deepcopy(user)
            user["orders"] = [f"{o}-{copy_index}" for o in user["orders"]]
            tiled["users"][f"{key}-{copy_index}"] = user
            for oid in seed["users"][key]["orders"]:
                tiled["orders"][f"{oid}-{copy_index}"] = seed["orders"][oid]
    result = retail_population(seed, tiled, rounds=10)
    assert not result["passed"]
    assert not result["checks"]["zip_sharing"]["passed"]
    assert not result["checks"]["shared_addresses"]["passed"]
    assert not result["checks"]["street_concentration"]["passed"]
    # Every customer's whole history repeats in the other copies.
    assert not result["checks"]["history_repeats"]["passed"]
    assert result["checks"]["natural_variation"]["p_values"]["order_status"] == 1


def test_chi_square_p_matches_known_values():
    assert chi_square_p(Counter(a=200, b=400), Counter(a=1, b=2)) == 1
    assert chi_square_p(Counter(a=1, c=1), Counter(a=1, b=1)) == 0
    # 100 vs 140 against even shares: chi-square 6.67 on one degree of freedom.
    assert abs(chi_square_p(Counter(a=100, b=140), Counter(a=1, b=1)) - 0.00982) < 1e-4


def test_street_weights_follow_seed_suffixes_and_cap_single_streets():
    streets = ["Broadway", "Oak Street", "Elm Street", "Pine Lane", "Ash Lane", "Fir Lane"]
    weights = share_matched_weights(
        streets, ["Broadway", "Main Street", "Hill Street"], street_suffix
    )
    share = Counter()
    for street, weight in zip(streets, weights):
        share[street_suffix(street)] += weight
    assert share["Street"] > share[""] > share["Lane"]
    limited = capped(weights, 0.25)
    assert abs(sum(limited) - 1) < 1e-9 and max(limited) <= 0.25 + 1e-12
    with pytest.raises(ValueError):
        capped(weights, 0.1)


@pytest.fixture(scope="module")
def realistic(seed):
    expanded, manifest = generate_retail(
        copy.deepcopy(seed),
        [f"k{i}" for i in range(1500)],
        11,
        geography_vocabulary=GEOGRAPHY,
        identity_vocabulary=IDENTITY,
        unique_baskets=False,
        reference=seed,
        style="seed",
    )
    additions = {
        "users": {k: v for k, v in expanded["users"].items() if k not in seed["users"]},
        "orders": {k: v for k, v in expanded["orders"].items() if k not in seed["orders"]},
        "products": expanded["products"],
    }
    return manifest, additions


def test_real_world_identities_are_unique_and_keep_seed_system_formats(seed, realistic):
    manifest, additions = realistic
    users = list(additions["users"].values())
    assert manifest["identities"] == "reviewed real-world vocabulary"
    assert not any(manifest["seed_format_mismatches"].values())
    assert set(manifest["personal_formats_not_in_seed"]) == {"emails", "street_numbers", "suites"}
    names = {(u["name"]["first_name"], u["name"]["last_name"]) for u in users}
    seed_names = {(u["name"]["first_name"], u["name"]["last_name"]) for u in seed["users"].values()}
    # Full names may repeat as real ones do, but never copy a seed customer's, and name
    # plus ZIP code stays unique for the tau2 lookup tool.
    assert not names & seed_names
    lookups = {
        (u["name"]["first_name"], u["name"]["last_name"], u["address"]["zip"]) for u in users
    }
    assert len(lookups) == len(users)
    emails = {u["email"] for u in users}
    assert len(emails) == len(users)
    assert not any(e.endswith("@example.com") for e in emails)
    assert len({e.rpartition("@")[2] for e in emails}) > 10
    homes = {tuple(sorted(u["address"].items())) for u in users}
    assert len(homes) == len(users)
    assert 0.5 < sum(not u["address"]["address2"] for u in users) / len(users) < 0.75
    for key, user in additions["users"].items():
        assert key == user["user_id"]
        assert user["name"]["first_name"] in IDENTITY["first_names"]
        assert user["name"]["last_name"] in IDENTITY["last_names"]
    result = retail_identities(seed, additions, IDENTITY, geography=GEOGRAPHY)
    assert result["passed"], result["checks"]
    for check in (
        "full_name_repeats",
        "heritage_coherence",
        "birth_year_coherence",
        "regional_email_providers",
        "residential_zip_codes",
        "house_numbers",
        "unit_numbers",
    ):
        assert check in result["checks"]


def test_identity_checks_fail_placeholder_identities(seed, build):
    _, _, additions = build
    result = retail_identities(seed, additions, IDENTITY, geography=GEOGRAPHY)
    assert not result["passed"]
    assert not result["checks"]["placeholder_emails"]["passed"]
    assert not result["checks"]["full_name_repeats"]["passed"]
    assert not result["checks"]["email_providers"]["passed"]


def test_fidelity_can_leave_personal_fields_to_the_identity_checks(seed, realistic):
    _, additions = realistic
    result = retail_fidelity(seed, additions, permutations=3, personal=False)
    assert result["users"]["passed"] and result["orders"]["passed"]
    compared = {f["feature"] for f in result["users"]["most_revealing_features"]}
    assert not compared & set(PERSONAL_FEATURES)
    # The departure from the seed's placeholders is reported, not hidden.
    assert result["personal_departures"]["auc"] > 0.95
    assert "passed" not in result["personal_departures"]


def test_identity_judge_counts_generated_and_control_flags_separately(monkeypatch):
    generated = [
        {
            "name": {"first_name": "Ana", "last_name": f"Ruiz{i}"},
            "email": f"ana{i}@gmail.com",
            "address": {
                "address1": f"{i} Oak Street",
                "address2": "",
                "city": "Austin",
                "state": "TX",
                "zip": "78701",
            },
        }
        for i in range(8)
    ]
    controls = [
        {**g, "email": g["email"].replace("gmail.com", "example.com")} for g in generated[:4]
    ]

    def flag_placeholders(prompt, output_model, *args, **kwargs):
        assert kwargs["backend"] == "gateway"
        flagged = [
            {"label": line.split(":", 1)[0], "reason": "example.com"}
            for line in prompt.splitlines()
            if "@example.com" in line
        ]
        return output_model(flagged=flagged)

    monkeypatch.setattr(blind_judge.model_cli, "call", flag_placeholders)
    result = blind_judge.identity_judge(
        generated, controls, rounds=2, per_round=4, controls_per_round=2, seed=3
    )
    assert result["generated_flag_rate"] == 0 and result["control_flag_rate"] == 1


def test_masked_judge_hides_personal_fields():
    user = {
        "user_id": "ana_ruiz_1234",
        "name": {"first_name": "Ana", "last_name": "Ruiz"},
        "email": "ana@gmail.com",
        "address": {
            "address1": "1 Oak",
            "address2": "",
            "city": "Austin",
            "state": "TX",
            "zip": "78701",
            "country": "USA",
        },
        "payment_methods": {},
    }
    order = {"order_id": "#W1", "user_id": "ana_ruiz_1234", "address": user["address"], "items": []}
    text = blind_judge.render(user, [order], mask_personal=True)
    assert "Ruiz" not in text and "gmail" not in text and "Oak" not in text and "78701" not in text
    assert "Austin" in text and "#W1" in text


def test_new_seed_style_builds_default_to_real_world_identities(seed):
    expanded, manifest = generate_retail(
        copy.deepcopy(seed), [f"d{i}" for i in range(600)], 3, reference=seed, style="seed"
    )
    assert manifest["identities"] == "reviewed real-world vocabulary"
    assert manifest["geography"] == "reviewed vocabulary"
    new = [u for k, u in expanded["users"].items() if k not in seed["users"]]
    assert not any(u["email"].endswith("@example.com") for u in new)


SPLITS = retail_departures(split_shipment_rate=0.2)


def test_seed_style_records_follow_the_seed_record_by_record(seed, realistic):
    _, additions = realistic
    result = retail_exact_rules(seed, additions, departures=SPLITS)
    assert result["passed"], result["failed"]
    assert result["checks"]["orders.fulfillment_count"]["declared_departures"]["2"]["count"]
    # Every dictionary lists its keys in an order the seed uses, at every nesting level.
    seed_orders = set(key_orders(seed["users"], ("users",)))
    seed_orders |= set(key_orders(seed["orders"], ("orders",)))
    generated = set(key_orders(additions["users"], ("users",)))
    generated |= set(key_orders(additions["orders"], ("orders",)))
    assert generated <= seed_orders
    cards = [
        p
        for u in additions["users"].values()
        for p in u["payment_methods"].values()
        if p["source"] == "credit_card"
    ]
    assert {c["last_four"][0] for c in cards} <= {
        p["last_four"][0]
        for u in seed["users"].values()
        for p in u["payment_methods"].values()
        if p["source"] == "credit_card"
    }
    balances = [
        p["balance"]
        for u in additions["users"].values()
        for p in u["payment_methods"].values()
        if p["source"] == "gift_card"
    ]
    assert balances and max(balances) <= 100 and all(float(b).is_integer() for b in balances)


def test_exact_rules_catch_values_the_seed_never_has(seed, realistic):
    _, additions = realistic
    broken = copy.deepcopy(additions)
    user = next(u for u in broken["users"].values() if u["payment_methods"])
    for payment in user["payment_methods"].values():
        if payment["source"] == "gift_card":
            payment["balance"] = 250.0
        if payment["source"] == "credit_card":
            payment["last_four"] = "0123"
    order = next(iter(broken["orders"].values()))
    broken["orders"][order["order_id"]] = dict(reversed(list(order.items())))
    result = retail_exact_rules(seed, broken, departures=SPLITS)
    assert "orders.key_order" in result["failed"]
    assert {"users.gift_balance", "users.last_four_first_digit"} & set(result["failed"])
    # Without the declared departures, split shipments are a value the seed never has and
    # baskets that never repeat an item miss a seed value.
    failed = retail_exact_rules(seed, additions)["failed"]
    assert {"orders.fulfillment_count", "orders.repeated_item"} <= set(failed)


def test_generated_orders_are_spread_through_the_table(seed, realistic):
    _, additions = realistic
    orders = list(additions["orders"].values())
    same = sum(a["user_id"] == b["user_id"] for a, b in itertools.pairwise(orders))
    assert same / len(orders) < 0.02
    position = {o["order_id"]: i for i, o in enumerate(orders)}
    for user in additions["users"].values():
        assert [position[o] for o in user["orders"]] == sorted(position[o] for o in user["orders"])


def test_interleaving_keeps_each_sequence_in_order():
    merged = interleave(list("abc"), [1, 2, 3, 4], random.Random(1))
    assert [x for x in merged if isinstance(x, str)] == list("abc")
    assert [x for x in merged if isinstance(x, int)] == [1, 2, 3, 4]
    histories = {"u": ["u1", "u2", "u3"], "v": ["v1", "v2"]}
    shuffled = shuffled_histories(histories, random.Random(2))
    assert sorted(shuffled) == ["u1", "u2", "u3", "v1", "v2"]
    assert [o for o in shuffled if o.startswith("u")] == ["u1", "u2", "u3"]
    assert [o for o in shuffled if o.startswith("v")] == ["v1", "v2"]


def test_names_agree_on_heritage_and_birth_cohort():
    model = RealisticIdentities(IDENTITY, unique_names=False)
    rng = random.Random(5)
    names = [model.name(rng) for _ in range(4000)]
    first_major, last_major = model.majority_groups()
    pairs = [(first_major.get(n["first_name"]), last_major.get(n["last_name"])) for n in names]
    pairs = [(a, b) for a, b in pairs if a and b]
    expected, independent = model.heritage_agreement()
    assert expected > independent + 0.05
    assert abs(sum(a == b for a, b in pairs) / len(pairs) - expected) < 0.03
    profiles = IDENTITY["first_name_profiles"]
    for name in names[:500]:
        decade = next(
            d
            for d in profiles[name["first_name"]]["decades"]
            if d.startswith(str(name["birth_year"])[:3])
        )
        assert profiles[name["first_name"]]["decades"][decade] > 0


def test_email_birth_year_reads_years_as_a_person_would():
    assert email_birth_year("maria.lopez1987") == 1987
    assert email_birth_year("jsmith84") == 1984
    assert email_birth_year("kev03") == 2003
    assert email_birth_year("anna.k21") is None
    assert email_birth_year("bob123") is None
    assert email_birth_year("dana_white") is None


def test_every_city_has_valid_area_codes_and_residential_zip_codes():
    claimed = {}
    for state, cities in GEOGRAPHY["states"].items():
        for city, entry in cities.items():
            assert entry["zip_codes"], (state, city)
            assert set(entry["zip_residents"]) == set(entry["zip_codes"])
            assert entry["area_codes"], (state, city)
            for code in entry["area_codes"]:
                assert len(code) == 3 and code[0] in "23456789" and code[1] != "9"
                assert code[1:] != "11" and code != "555"
                assert claimed.setdefault(code, state) == state, code
            assert 0 <= entry["unit_share"] <= 1
