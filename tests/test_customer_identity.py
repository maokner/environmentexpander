import copy

from expander.customer_identity import customer_quality, presentation_customers


def cohort():
    names = [
        ("Luis", "Quintero"),
        ("Priya", "Ramanathan"),
        ("Jamal", "Okafor"),
        ("Hannah", "Bergstrom"),
        ("Diego", "Salazar"),
        ("Mei", "Wu"),
        ("Tarek", "Haddad"),
        ("Erin", "OConnell"),
        ("Kwame", "Mensah"),
        ("Asha", "Kapoor"),
    ]
    return {
        "users": {
            str(i): {
                "name": {"first_name": first, "last_name": last},
                "email": f"{first}.{last}@example.com",
                "address": {"zip": str(i)},
            }
            for i, (first, last) in enumerate(names)
        }
    }


def good():
    data = cohort()
    emails = [
        "luis.quintero@gmail.com",
        "priya_ramanathan@outlook.com",
        "jokafor@yahoo.com",
        "hannah-bergstrom@icloud.com",
        "diegos@hotmail.com",
        "mei.wu42@proton.me",
        "haddad.tarek@fastmail.com",
        "erinoconnell@mail.com",
        "kwame_mensah@aol.com",
        "asha-kapoor@live.com",
    ]
    for user, email in zip(data["users"].values(), emails):
        user["email"] = email
    return data


def test_demo_emails_are_stable_unique_varied_and_leave_evidence_untouched():
    data = cohort()
    before = copy.deepcopy(data)
    result = presentation_customers(data)
    assert data == before
    assert presentation_customers(data) == result
    assert len({u["email"] for u in result["users"].values()}) == 10
    assert len({u["email"].split("@")[1] for u in result["users"].values()}) >= 4
    assert all("example." not in u["email"] for u in result["users"].values())


def test_quality_accepts_varied_customers_and_rejects_old_placeholder_output():
    assert customer_quality({"users": {}}, good())["passed"]
    assert not customer_quality({"users": {}}, cohort())["passed"]


def test_quality_rejects_single_provider_and_single_format():
    data = good()
    for user in data["users"].values():
        user["email"] = user["email"].split("@")[0] + "@gmail.com"
    assert not customer_quality({"users": {}}, data)["passed"]
    data = good()
    for user in data["users"].values():
        user["email"] = (
            user["name"]["first_name"].lower()
            + "."
            + user["name"]["last_name"].lower()
            + "@"
            + user["email"].split("@")[1]
        )
    assert not customer_quality({"users": {}}, data)["passed"]


def test_quality_rejects_reused_name_even_with_different_zip_and_email():
    data = good()
    original = {"users": {"old": copy.deepcopy(data["users"]["0"])}}
    original["users"]["old"]["address"]["zip"] = "99999"
    original["users"]["old"]["email"] = "different@gmail.com"
    assert not customer_quality(original, data)["passed"]


def test_quality_rejects_malformed_and_duplicate_addresses():
    for email in ("broken@@gmail.com", "white space@gmail.com", "x@b4.example.org", "x@demo.test"):
        data = good()
        data["users"]["0"]["email"] = email
        assert not customer_quality({"users": {}}, data)["passed"]
    data = good()
    data["users"]["0"]["email"] = data["users"]["1"]["email"]
    assert not customer_quality({"users": {}}, data)["passed"]


def test_demo_preserves_already_varied_generated_emails():
    data = good()
    assert presentation_customers(data) == data


def test_name_derived_email_formats_with_suffixes_are_classified():
    from expander.customer_identity import email_style

    name = {"first_name": "Ada", "last_name": "Lake"}
    assert email_style({"name": name, "email": "alake42@gmail.com"}) == "flast"
    assert email_style({"name": name, "email": "ada_lake12@gmail.com"}) == "first_last"
    assert email_style({"name": name, "email": "ada.lake12@gmail.com"}) == "first.lastNN"
