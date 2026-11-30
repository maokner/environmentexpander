import copy
import json
from collections import Counter
from pathlib import Path

import pytest

from expander import blind_judge
from expander.fidelity import auc, chi_square_p, retail_fidelity, retail_population
from expander.retail_generation import (
    capped,
    generate_retail,
    length_matched_weights,
    share_matched_weights,
    street_suffix,
)
from expander.tau_expansion import audit

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "runs/tau2-upstream/data/tau2/domains/retail/db.json"
VOCABULARY = json.loads((ROOT / "recipes/retail-name-vocabulary.json").read_text())
GEOGRAPHY = json.loads((ROOT / "recipes/retail-geography-vocabulary.json").read_text())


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
    assert manifest["template_sampling"] == "with replacement"
    streets = set(GEOGRAPHY["streets"])
    seed_states = {u["address"]["state"] for u in seed["users"].values()}
    for user in additions["users"].values():
        address = user["address"]
        number, street = address["address1"].split(" ", 1)
        assert street in streets and number.isdigit() and len(address["zip"]) == 5
        prefixes = GEOGRAPHY["states"][address["state"]].get(address["city"], {})
        seed_prefixes = {
            u["address"]["zip"][:3]
            for u in seed["users"].values()
            if u["address"]["city"] == address["city"]
        }
        assert address["zip"][:3] in set(prefixes.get("zip_prefixes", [])) | seed_prefixes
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
