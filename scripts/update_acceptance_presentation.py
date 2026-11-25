"""Add the November 19 acceptance evidence to the existing local presentation.

Reads the completed receipts, writes sanitized copies and a hashed bundle under
``demos/pipeline/site/acceptance-20261119/``, and replaces the ``#acceptance`` section of
the presentation. The November 18 section keeps its measurements and is labeled as the
historical release. Run it again after regenerating any receipt.
"""

import hashlib
import html
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "demos/pipeline/site"
OUT = SITE / "acceptance-20261119"
RETAIL = ROOT / "runs/retail-r2-20261118"
TELECOM = ROOT / "runs/telecom-native-20261119"
DISCOVERY = ROOT / "runs/discovery-20261119"
EXPERIMENT = ROOT / "experiments/discovery-20261119"
DROP_KEYS = {"base_url", "api_key", "authorization", "headers"}
SECRET = re.compile(r"(sk-[A-Za-z0-9]{12,}|EXPANDER_GATEWAY_API_KEY|Bearer\s+\S+)")


def load(path):
    return json.loads(Path(path).read_text())


def sanitize(value):
    """Remove local paths and gateway connection details from a receipt."""
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items() if k.lower() not in DROP_KEYS}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        value = value.replace(str(ROOT) + "/", "").replace(str(ROOT), ".")
        return re.sub(r"/home/[^/\s\"']+", "~", value)
    return value


def check_clean(text, name):
    if "/home/" in text or SECRET.search(text):
        raise SystemExit(f"{name} still contains a local path or credential")


def publish():
    """Write sanitized receipts and return {published name: sha256}."""
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    telecom = load(TELECOM / "acceptance.json")
    first = telecom["builds"][0]
    build = next((TELECOM / f"builds/seed-{first['seed']}").iterdir())
    json_files = {
        "retail-coverage-acceptance.json": RETAIL / "acceptance.json",
        "retail-tool-parity.json": RETAIL / "adapter-validation.json",
        "retail-recipe.json": ROOT / "recipes/retail-release.json",
        "telecom-native-acceptance.json": TELECOM / "acceptance.json",
        "telecom-recipe.json": ROOT / "recipes/telecom-native.json",
        f"telecom-native-worker-{first['seed']}.json": build / "native-receipt.json",
        "discovery-freeze-0-before-model.json": DISCOVERY / "freeze-0-before-model.json",
        "discovery-freeze-1-raw-proposals.json": DISCOVERY / "freeze-1-raw-proposals.json",
        "discovery-freeze-2-raw-proposals.json": DISCOVERY / "freeze-2-raw-proposals.json",
        "discovery-raw-proposal-given-to-reviewer.json": DISCOVERY
        / "review/workspace/raw-proposal.json",
        "discovery-freeze-4-reviewed.json": DISCOVERY / "freeze-4-reviewed.json",
        "discovery-review-log.json": DISCOVERY / "review/workspace/review-log.json",
        "discovery-reviewed-recipe.json": DISCOVERY / "review/workspace/reviewed-recipe.json",
        "discovery-score.json": DISCOVERY / "score-1-raw-proposals.json",
        "discovery-validation.json": DISCOVERY / "validation.json",
        "discovery-held-out-key.json": EXPERIMENT / "expected-rules.json",
    }
    for name, source in json_files.items():
        text = json.dumps(sanitize(load(source)), indent=2) + "\n"
        check_clean(text, name)
        (OUT / name).write_text(text)
    for name, source in {
        "discovery-handbook.md": EXPERIMENT / "docs.md",
        "acceptance-2026-11-19.md": ROOT / "docs/acceptance-2026-11-19.md",
    }.items():
        text = source.read_text()
        check_clean(text, name)
        (OUT / name).write_text(text)
    for name, source in {
        f"telecom-expanded-{first['seed']}.sqlite": build / "clean.sqlite",
        f"telecom-expanded-native-{first['seed']}.json": build / "expanded-native.json",
    }.items():
        shutil.copyfile(source, OUT / name)
    hashes = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(OUT.iterdir())
        if p.is_file()
    }
    (OUT / "manifest.json").write_text(
        json.dumps(
            {"release": "environmentexpander-acceptance-20261119", "files": hashes}, indent=2
        )
        + "\n"
    )
    with ZipFile(OUT / "acceptance-20261119.zip", "w", ZIP_DEFLATED) as z:
        for p in sorted(OUT.iterdir()):
            if p.is_file() and p.suffix != ".zip":
                z.write(p, f"acceptance-20261119/{p.name}")
    return hashes


def esc(value):
    return html.escape(str(value))


def number(value):
    if isinstance(value, float):
        return f"{value:,.1f}" if value != int(value) else f"{int(value):,}"
    return f"{value:,}" if isinstance(value, int) else str(value)


def category(value):
    if isinstance(value, list):
        return " / ".join(str(v) for v in value)
    return str(value)


def mark(passed):
    return '<span class="pass">pass</span>' if passed else '<span class="fail">fail</span>'


def caught(found):
    return '<span class="pass">caught</span>' if found else '<span class="fail">missed</span>'


def table(headers, rows, cls=""):
    head = "".join(f"<th>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    attr = f' class="{cls}"' if cls else ""
    return f'<div class="table-scroll"><table{attr}><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def pre(value):
    return f"<pre>{esc(json.dumps(value, indent=2))}</pre>"


def link(name, label, version):
    return f'<a href="/acceptance-20261119/{name}?v={version}">{label}</a>'


def retail_section(v):
    a = load(RETAIL / "acceptance.json")
    parity = load(RETAIL / "adapter-validation.json")
    pinned = {b["id"]: b for b in a["pinned"]["coverage"]["behaviors"]}
    seeds = [b["seed"] for b in a["builds"]]
    builds = {b["seed"]: {x["id"]: x for x in b["coverage"]["behaviors"]} for b in a["builds"]}
    policy = {
        "seed_frequency": "Seed frequency",
        "minimum": "Rare-case minimum",
        "departure": "Departure",
    }
    summary = []
    for bid, old in pinned.items():
        passes = sum(builds[s][bid]["passed"] for s in seeds)
        failed = sum(not c["passed"] for c in old["categories"])
        summary.append(
            [
                f"<code>{esc(bid)}</code><br><small>{esc(old['description'])}</small>",
                policy[old["policy"]],
                mark(old["passed"])
                + (f" ({failed} of {len(old['categories'])} categories)" if failed else ""),
                f"{passes} of {len(seeds)} seeds " + mark(passes == len(seeds)),
            ]
        )
    old_fails = sum(not b["passed"] for b in pinned.values())
    details = []
    for bid, old in pinned.items():
        tables = [{json.dumps(c["category"]): c for c in old["categories"]}] + [
            {json.dumps(c["category"]): c for c in builds[s][bid]["categories"]} for s in seeds
        ]
        keys = list(dict.fromkeys(k for t in tables for k in t))
        rows = []
        for key in keys:
            ref = next(t[key] for t in tables if key in t)
            if "minimum_count" in ref:
                target = f"at least {number(ref['minimum_count'])}"
            else:
                target = f"{number(ref['expected_count'])} ± {number(ref['allowed_deviation'])}"

            def cell(row):
                if row is None:
                    return "0"
                return number(row["observed_count"]) + ("" if row["passed"] else " " + mark(False))

            rows.append(
                [esc(category(ref["category"])), number(ref["seed_count"]), target]
                + [cell(t.get(key)) for t in tables]
            )
        note = ""
        if old["policy"] == "departure":
            note = f'<p class="note">Reviewed departure: {esc(next(c["rationale"] for c in load(ROOT / "recipes/retail-release.json")["coverage"] if c["id"] == bid))}</p>'
        details.append(
            f"<details><summary>{esc(bid)}: {esc(old['description'])}</summary>{note}"
            + table(
                [
                    "Category",
                    "Seed count (1,000 orders / 500 customers)",
                    "Target for 15,000 / 7,500",
                    "Nov 18 pinned",
                ]
                + [f"Seed {s}" for s in seeds],
                rows,
            )
            + "</details>"
        )
    sql_agree = all(b["independent_sql_agrees"] for b in a["builds"])
    corruptions = table(
        ["Deliberate corruption of a passing build", "Behaviors that failed"],
        [
            [
                esc(name.replace("_", " ")),
                ", ".join(f"<code>{esc(x)}</code>" for x in c["failed_behaviors"]),
            ]
            for name, c in a["coverage_corruptions"].items()
        ],
    )
    control = a["negative_control_one_seed_sized_cohort"]
    native = a["native"]
    ops = table(
        ["Native operation on a generated record", "What changed"],
        [
            [
                f"<code>{esc(op['method'])}</code><br><small>{esc(op['record'])}</small>",
                esc(
                    {
                        "cancel_pending_order": lambda o: (
                            f"Status {o['result_status']}; refund {o['refund']['amount']:.2f} to {o['refund']['payment_method_id']}; gift card balance {o['gift_card_balance_before']:.2f} to {o['gift_card_balance_after']:.2f}"
                        ),
                        "modify_pending_order_address": lambda o: (
                            f"Shipping address {o['address_before']['city']}, {o['address_before']['state']} to profile address {o['address_after']['city']}, {o['address_after']['state']}"
                        ),
                        "return_delivered_order_items": lambda o: (
                            f"Status {o['result_status']}; return items {', '.join(o['return_items'])}"
                        ),
                    }[op["method"]](op)
                ),
            ]
            for op in native["state_changes"]
        ],
    )
    example = a["examples"]["alternate_shipping_other_state"]

    def away(bid, source, home):
        """Records outside the home category, as "n of total"."""
        if source == "seed_count":
            cats = [(c["category"], c["seed_count"], True) for c in pinned[bid]["categories"]]
        elif source is None:
            cats = [
                (c["category"], c["observed_count"], c["passed"]) for c in pinned[bid]["categories"]
            ]
        else:
            values = {
                (
                    n,
                    sum(
                        c["observed_count"]
                        for c in builds[s][bid]["categories"]
                        if c["category"] != home
                    ),
                )
                for s in source
                for n in [sum(c["observed_count"] for c in builds[s][bid]["categories"])]
            }
            if len(values) != 1:
                return "varies by seed"
            total, n = values.pop()
            return f'<span class="pass">{n:,} of {total:,}</span>'
        total = sum(c[1] for c in cats)
        n = sum(c[1] for c in cats if c[0] != home)
        text = f"{n:,} of {total:,}"
        return text if source == "seed_count" else f'<span class="fail">{text}</span>'

    return f"""<h3 id="acceptance-coverage">1. Behavioral coverage is now a release acceptance check</h3>
<p>The pinned November 18 retail release shipped all 15,000 generated orders to the customer's profile address. The seed ships 200 of 1,000 orders elsewhere. Integrity checks passed anyway, because every order was individually valid. Coverage now compares expected and observed category counts from a reviewed recipe, and a failed behavior blocks the build.</p>
{
        table(
            [
                "Alternate shipping",
                "Seed",
                "Nov 18 pinned",
                f"Corrected, each of {len(seeds)} seeds",
            ],
            [
                [
                    "Orders shipped away from the profile address",
                    away("alternate-shipping-address", "seed_count", "profile"),
                    away("alternate-shipping-address", None, "profile"),
                    away("alternate-shipping-address", seeds, "profile"),
                ],
                [
                    "Customers with at least one such order",
                    away("alternate-address-customers", "seed_count", 0),
                    away("alternate-address-customers", None, 0),
                    away("alternate-address-customers", seeds, 0),
                ],
            ],
        )
    }
<p>Three policies are kept distinct. <strong>Seed-frequency</strong> targets keep each category within four binomial standard deviations of its seed share and forbid categories the seed never has. <strong>Rare-case minimums</strong> require at least 15 examples of valid cases the seed has only 1 to 22 times. <strong>Departures</strong> state reviewed shares and a written rationale; split shipments are the only retail departure.</p>
{table(["Reviewed behavior", "Policy", "Nov 18 pinned release", "Corrected candidate"], summary)}
<p>The pinned release fails {old_fails} of {
        len(pinned)
    } behaviors and its five file hashes are unchanged before and after the check. The corrected generator copies whole seed customer histories (payment structure, status, basket size, payment source, transaction pattern, fulfillment and address shape) with new names, addresses, baskets and identifiers. Templates come only from the upstream seed and cycle through every seed customer, so frequencies match exactly at 7,500 customers. An independent SQL projection reproduces the seed and generated counts {
        "on every seed" if sql_agree else '<span class="fail">with disagreements</span>'
    }.</p>
<details><summary>Expected and observed counts for every behavior and seed</summary>{
        "".join(details)
    }</details>
<p>A seed-sized control of 500 customers matches seed shares but fails {
        ", ".join(f"<code>{esc(x)}</code>" for x in control["coverage_failed"])
    }. Each deliberate corruption fails the behaviors it targets:</p>
{corruptions}
<p>The native tau2 backend read all {
        number(native["get_order_details_on_every_generated_order"])
    } generated orders and {
        number(native["get_user_details_on_every_generated_customer"])
    } generated customers, then changed generated records. A fresh load restored them. All {
        parity["tools_checked"]
    } exported Python tool bindings matched native observations: {
        parity["successful_calls"]
    } successful calls and {parity["matching_native_rejections"]} expected rejections.</p>
{ops}
<details><summary>A generated customer whose order ships to another state</summary>{
        pre(example)
    }</details>
<p>{link("retail-coverage-acceptance.json", "Retail coverage receipt", v)} · {
        link("retail-recipe.json", "Reviewed retail behaviors", v)
    } · {link("retail-tool-parity.json", "All-tool parity", v)}</p>"""


def telecom_section(v):
    t = load(TELECOM / "acceptance.json")
    first = t["builds"][0]
    seed_rows = t["seed_round_trip"]["row_counts"]
    rows = []
    for b in t["builds"]:
        counts = b["resolved_target_counts"]
        independent = b["independent"]["checks"]
        rows.append(
            [
                str(b["seed"]),
                ", ".join(
                    f"{counts[table_name] - seed_rows[table_name]:,} {label}"
                    for table_name, label in [
                        ("customer", "customers"),
                        ("line", "lines and devices"),
                        ("bill", "bills"),
                        ("bill_line_item", "bill items"),
                        ("payment_method", "payment methods"),
                    ]
                ),
                mark(b["product_audit_hard_pass"] and all(b["joined_checks"].values())),
                mark(b["coverage_passed"]),
                f"{sum(c['violations'] == 0 for c in independent.values())} of {len(independent)} "
                + mark(all(c["violations"] == 0 for c in independent.values())),
                mark(b["expanded_sqlite_native_round_trip_lossless"]),
                f"{sum(b['native']['reads'].values()):,} reads, {len(b['native']['operations'])} operations "
                + mark(b["native"]["passed"]),
            ]
        )
    ops = table(
        ["Native tool", "Records changed", "Result"],
        [
            [
                f"<code>{esc(o['tool'])}</code>",
                esc(", ".join(o["changed_records"]) or "none"),
                (mark(o["ok"]) + " ")
                + esc(
                    o.get("error") or ("" if not isinstance(o.get("result"), str) else o["result"])
                )[:160],
            ]
            for o in first["native"]["operations"]
        ],
    )
    refuel = first["native"]["checks"]["refuel_charges_the_generated_draft_bill"]["detail"]
    corruptions = table(
        ["Corruption of generated records", "Product audit", "Independent SQL"],
        [
            [
                esc(name.replace("_", " ")),
                (
                    ", ".join(f"<code>{esc(x)}</code>" for x in c["product_failed_checks"])
                    or '<span class="fail">missed</span>'
                ),
                (
                    ", ".join(f"<code>{esc(x)}</code>" for x in c["independent_failed_checks"])
                    or "none (coverage only)"
                ),
            ]
            for name, c in first["corruptions"].items()
        ],
    )
    coverage = load(ROOT / "recipes/telecom-native.json")["coverage"]
    departures = "".join(
        f"<li><code>{esc(c['id'])}</code>: {esc(c['rationale'])}</li>"
        for c in coverage
        if c["policy"] == "departure"
    )
    return f"""<h3 id="acceptance-telecom">2. Full native tau² telecom: native to SQLite to native</h3>
<p>The complete native telecom document (plans, devices, customers, payment methods, lines, bills and nested bill items) maps to seven SQLite tables and back. Native to SQLite to native returns the identical document, and SQLite to native to SQLite returns identical rows. List order is kept in position columns. A document SQLite cannot represent, such as one line listed by two customers, is rejected before any file is written.</p>
<p>The seed is imported and expanded with the ordinary generic SQLite path and a reviewed recipe. New generic features made this possible: nested bundles (a customer owns lines, devices, payment methods and bills; each bill owns its items), references limited to the same customer's bundle, one plan charge per customer line on every bill, foreign-key lookups for prices and safe format templates for descriptions. Whole-history templates keep bill status sequences at seed shares. The first build was refused by coverage, with 32 Disputed first bills against 83 expected. Generation was fixed and the tolerance was left unchanged.</p>
{table(["Seed", "Added", "Product audit", "Coverage", "Independent invariants", "Lossless native export", "Pinned native backend"], rows)}
<p>The pinned native <code>TelecomDB</code> accepted every expanded document, found every seed record unchanged, and answered native reads on every generated customer, line, device and bill. Each state-changing tool changed exactly the expected records. For example, <code>refuel_data</code> raised generated Draft bill {esc(refuel["bill"])} from {refuel["before"]:.2f} to {refuel["after"]:.2f}. Mutated native state round-trips through SQLite, and a fresh load restores the pristine hash.</p>
{ops}
{corruptions}
<p>Declared departures, shown with their reviewed shares in the receipt:</p><ul>{departures}</ul>
<details><summary>A generated customer with lines, devices and bills (seed {first["seed"]})</summary>{pre(first["example"])}</details>
<p class="note">The November 18 telecom SQLite projection is preserved below as historical. It was never loaded natively: its minimal schema dropped native fields and its <code>expanded-</code> identifiers broke native prefix routing.</p>
<p>{link("telecom-native-acceptance.json", "Telecom acceptance receipt", v)} · {link(f"telecom-native-worker-{first['seed']}.json", "Native worker receipt", v)} · {link("telecom-recipe.json", "Reviewed telecom recipe", v)} · {link(f"telecom-expanded-{first['seed']}.sqlite", "Expanded SQLite", v)} · {link(f"telecom-expanded-native-{first['seed']}.json", "Expanded native JSON", v)}</p>"""


def discovery_section(v):
    s = load(DISCOVERY / "score-1-raw-proposals.json")
    val = load(DISCOVERY / "validation.json")
    key = load(EXPERIMENT / "expected-rules.json")
    scored = [p for p in s["proposals"] if p.get("score")]
    labels = {
        "hit": "hit",
        "soft": "note only",
        "omitted": "omitted",
        "malformed": "malformed",
        "weaker": "weaker",
        "false": "false",
    }

    def counts(status):
        return ", ".join(f"{n} {labels.get(k, k)}" for k, n in Counter(status).most_common())

    rows = []
    for rule in key["rules"]:
        rid = rule["id"]
        statuses = [p["score"]["status"][rid] for p in scored]
        corruption = val["corruptions"].get(rid)
        rows.append(
            [
                f"<code>{esc(rid.split('-')[0])}</code> {esc(rule['statement'])}",
                ("critical" if rule["critical"] else "")
                + ("" if rule["expressible"] else "<br><small>not expressible</small>"),
                esc(counts(statuses)),
                esc(
                    labels.get(
                        val["reviewed_score"]["status"][rid], val["reviewed_score"]["status"][rid]
                    )
                ),
                (
                    "product "
                    + caught(corruption["caught_by_product"])
                    + "<br>independent "
                    + caught(corruption["caught_independently"])
                )
                if corruption
                else "",
            ]
        )
    mistakes = {}
    for p in scored:
        for extra in p["score"]["extras"]:
            if extra.get("label") in ("false", "malformed"):
                r = extra["rule"]
                mistakes.setdefault((extra["label"], extra["rationale"]), r)
    malformed_r1 = next(
        p["error"]
        for p in s["proposals"]
        if p.get("error") and "capacity_field is required" in p["error"]
    )
    mistake_rows = [
        [
            label,
            esc(r.get("guidance") or r.get("evidence") or ""),
            f"<code>{esc(r['template'])}</code> on <code>{esc(r['table'])}</code>"
            + (f", amount <code>{esc(r['amount_field'])}</code>" if r.get("amount_field") else "")
            + (
                f", target <code>{esc(r['target_table'])}.{esc(r['target_field'])}</code>"
                if r.get("target_table")
                else ""
            ),
            esc(why),
        ]
        for (label, why), r in mistakes.items()
    ]
    usage = s["usage"]
    first, every = s["first_attempts"], s["all_captured"]
    reviewer = val["reviewer"]
    effort = reviewer["effort"]
    reviewed = val["reviewed_score"]

    def rate(summary, slots_label):
        low, high = summary["hit_rate_wilson_95"]
        return (
            f"{summary['hits']} of {summary['rule_slots']} {slots_label} hit "
            f"(95% Wilson {low:.0%} to {high:.0%}), "
            f"{summary['false_rules']} false rules, {summary['trap_hits']} traps"
        )

    stages = table(
        ["Stage", "Result"],
        [
            [
                "Raw proposals (DeepSeek Flash through the configured gateway)",
                (
                    f"{s['runs']} runs, {s['attempts']} attempts, "
                    f'<span class="fail">{s["valid_recipes"]} valid recipes</span>. '
                    "Every attempt failed schema validation."
                ),
            ],
            ["First captured attempt per run", rate(first, "expressible rule slots")],
            ["All captured attempts", rate(every, "rule slots")],
            [
                "Provider usage",
                (
                    f"{usage['calls_with_usage']} calls with usage: "
                    f"{number(usage['total_tokens'])} tokens "
                    f"({number(usage['cached_prompt_tokens'])} cached prompt). "
                    f"{usage['calls_without_usage']} earlier attempts lost before rejected outputs "
                    "were logged. No dollar cost reported."
                ),
            ],
            [
                "Review (fresh-context AI subagent, no key access)",
                (
                    f"{effort['rule_decisions']} decisions, {effort['rule_edits']} edits, "
                    f"{effort['rules_rejected']} rejections, {effort['rules_added']} additions, "
                    f"{effort['build_iterations']} builds, "
                    f"{reviewer['reviewer_usage']['wall_seconds'] / 60:.1f} minutes, "
                    f"{number(reviewer['reviewer_usage']['tokens'])} tokens"
                ),
            ],
            [
                "Reviewed recipe",
                (
                    f"{reviewed['hits']} of 10 expressible rules hit, "
                    f"{reviewed['false_rule_count']} false rules. "
                    "The build passes all 16 key rules under independent SQL."
                ),
            ],
            [
                "Corrupted generated records, one per critical rule",
                (
                    f"Product caught {val['critical_expressible_caught_by_product']} of "
                    f"{val['critical_expressible']} expressible and "
                    f"{val['critical_inexpressible_caught_by_product']} of "
                    f"{val['critical_inexpressible']} inexpressible. "
                    "Independent checks caught all."
                ),
            ],
        ],
    )
    per_rule = table(
        ["Held-out rule", "Kind", "Raw proposals", "Reviewed", "Corruption caught"], rows
    )
    mistake_table = table(
        ["Kind", "Model's stated rule", "How it was encoded", "Why it is wrong"], mistake_rows
    )
    malformed = esc(malformed_r1[:600])
    links = " · ".join(
        link(name, label, v)
        for name, label in [
            ("discovery-score.json", "Scores and every captured proposal"),
            ("discovery-freeze-1-raw-proposals.json", "Frozen raw proposals"),
            ("discovery-review-log.json", "Review log"),
            ("discovery-reviewed-recipe.json", "Reviewed recipe"),
            ("discovery-validation.json", "Validation and corruptions"),
            ("discovery-held-out-key.json", "Held-out key"),
            ("discovery-handbook.md", "Handbook given to the model"),
        ]
    )
    return f"""<h3 id="acceptance-discovery">3. Held-out rule discovery on an unfamiliar schema</h3>
<p>The fixture is a community-garden allotment database with five tables the product had never seen. The model saw only what <code>expander recommend</code> sends: the schema, five sample rows per table, the handbook and the starter recipe. Sixteen expected rules and six seed traps were written separately and hashed before any model call. Raw proposals were frozen before review, and the reviewed recipe was frozen before scoring.</p>
{stages}
<details><summary>Per-rule outcomes across 10 captured proposals, review and corruption tests</summary>{per_rule}</details>
<details><summary>Model mistakes: false rules reject valid seed records, malformed rules cannot run</summary>
{mistake_table}
<p>A typical malformed output, rejected by schema validation:</p><pre>{malformed}</pre></details>
<p>{links}</p>"""


def render(version):
    return f"""<section id="acceptance">
<p class="note">New tested artifacts · November 19, 2026 · separate from the historical November 18 release below</p>
<h2>Acceptance: coverage, native telecom and rule discovery</h2>
<p>Each result below comes from a receipt produced by a rerunnable script. Downloads are sanitized: local paths and gateway connection details are removed.</p>
<p><a href="/acceptance-20261119/acceptance-20261119.zip?v={version}">Download all receipts</a> · {link("manifest.json", "SHA-256 manifest", version)} · {link("acceptance-2026-11-19.md", "Acceptance notes and limitations", version)}</p>
{retail_section(version)}
{telecom_section(version)}
{discovery_section(version)}
<h3>Remaining limitations</h3>
<ul>
<li>No discovery run produced a valid recipe without review, the reviewer was an AI subagent, and the product does not enforce the five rules its recipe language cannot express.</li>
<li>The telecom product audit misses a contact phone equal to another customer's line number; only the independent check catches it.</li>
<li>New telecom bills carry only plan charges and every new customer has a line, both declared departures. The four-customer telecom seed means templates repeat heavily.</li>
<li>Retail coverage matches seed shares exactly because templates cycle through every seed customer, so it adds no unseen history shapes beyond the declared split-shipment departure.</li>
</ul>
</section>
"""


def main():
    hashes = publish()
    version = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()[:16]
    page = SITE / "details.html"
    text = page.read_text()
    text = re.sub(r'<section id="acceptance">.*?</section>\n', "", text, flags=re.DOTALL)
    section = render(version)
    check_clean(section, "acceptance section")
    if '<section id="release">' not in text:
        raise SystemExit("The historical release section is missing")
    text = text.replace('<section id="release">', section + '<section id="release">', 1)
    text = text.replace(
        '<p class="note">Today\'s completed expansion · November 18, 2026</p>',
        '<p class="note">Historical release · November 18, 2026 · measurements unchanged</p>',
    )
    text = text.replace(
        "SQLite projection. Native telecom environment/tools were not verified.</td>",
        'SQLite projection. Native telecom environment/tools were not verified. Superseded by the <a href="#acceptance-telecom">native telecom round trip</a>.</td>',
    )
    nav = '<a href="#acceptance">Nov 19 acceptance</a><a href="#release">Nov 18 release</a>'
    text = re.sub(
        r'<a href="#acceptance">[^<]*</a><a href="#release">[^<]*</a>|<a href="#release">[^<]*</a>',
        nav,
        text,
        count=1,
    )
    # The CDN otherwise replaces example email addresses with a script-dependent link,
    # which the page's script policy blocks, so records would show "[email protected]".
    if "<!--email_off-->" not in text:
        text = text.replace("<body>", "<body><!--email_off-->", 1)
        text = text.replace("</body>", "<!--/email_off--></body>", 1)
    page.write_text(text)
    print(json.dumps({"version": version, "files": len(hashes)}))


if __name__ == "__main__":
    main()
