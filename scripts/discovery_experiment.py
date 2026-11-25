"""Held-out rule-discovery experiment on an unfamiliar SQLite schema.

Stages, each writing hashed receipts under the experiment directory:

    freeze    hash the held-out key, fixture builder and model inputs before any model call
    propose   run the product recommender (bounded gateway calls) and freeze raw proposals
    score     compare frozen proposals and the reviewed recipe with the held-out key
    validate  build the reviewed recipe, run independent checks and deliberate corruptions

The model sees only what `expander recommend` sends: the schema with five sample rows per
table, the handbook, and the starter recipe. The key never enters a model input.
"""

import argparse
import hashlib
import json
import math
import sqlite3
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPERIMENT = ROOT / "runs/discovery-20261119"
GUIDANCE = "Add realistic records to every table."
ADD_ROWS = 30


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def save(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def cli(*args, check=True):
    result = subprocess.run(
        [sys.executable, "-m", "expander.cli", *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    if check and result.returncode:
        raise RuntimeError(result.stderr or result.stdout)
    return result


def freeze(root):
    manifest = {
        "frozen_at": now(),
        "stage": "before any model call",
        "heldout": {p.name: sha256(p) for p in sorted((root / "heldout").iterdir()) if p.is_file()},
        "model_inputs": {
            p.name: sha256(p) for p in sorted((root / "inputs").iterdir()) if p.is_file()
        },
        "recommender_source": {
            name: sha256(ROOT / "expander" / name) for name in RECOMMENDER_SOURCE
        },
    }
    target = root / "freeze-0-before-model.json"
    if target.exists():
        raise SystemExit(f"{target} already exists; the key is frozen once")
    save(target, manifest)
    print(json.dumps(manifest, indent=2))


RECOMMENDER_SOURCE = ("recipe.py", "model_cli.py", "gateway.py", "spec.py", "database.py")


def propose(root, runs, first, receipt_name):
    target = root / receipt_name
    if target.exists():
        raise SystemExit(f"{target} exists; raw proposals are frozen once")
    freeze_manifest = json.loads((root / "freeze-0-before-model.json").read_text())
    for name, digest in freeze_manifest["heldout"].items():
        assert sha256(root / "heldout" / name) == digest, f"held-out {name} changed"
    for name, digest in freeze_manifest["model_inputs"].items():
        assert sha256(root / "inputs" / name) == digest, f"input {name} changed"
    receipts = []
    for run in range(first, first + runs):
        env = root / f"proposals/run-{run}/environment"
        if env.exists():
            raise SystemExit(f"{env} exists; proposals are never overwritten")
        cli(
            "import",
            root / "inputs/allotments.sqlite",
            env,
            "--docs",
            root / "inputs/docs.md",
        )
        output = root / f"proposals/run-{run}/proposal.json"
        started = time.monotonic()
        result = cli(
            "recommend",
            env,
            output,
            "--backend",
            "gateway",
            "--add-rows",
            ADD_ROWS,
            "--guidance",
            GUIDANCE,
            check=False,
        )
        seconds = time.monotonic() - started
        calls = []
        log = env / "calls.jsonl"
        if log.exists():
            for line in log.read_text().splitlines():
                entry = json.loads(line)
                calls.append(
                    {
                        "usage": entry.get("usage"),
                        "duration_seconds": round(entry.get("duration", 0), 3),
                        "cache_hit": entry.get("cache_hit"),
                        "settings": entry.get("generation_settings"),
                    }
                )
        rejected = env / "rejected-recommendations.jsonl"
        rejected_calls = env / "rejected-calls.jsonl"
        rejected_usage = (
            [json.loads(line).get("usage") for line in rejected_calls.read_text().splitlines()]
            if rejected_calls.exists()
            else []
        )
        receipt = {
            "run": run,
            "finished_at": now(),
            "exit_code": result.returncode,
            "error": (result.stderr or "")[-2000:] if result.returncode else None,
            "wall_seconds": round(seconds, 3),
            "accepted_calls": len(calls),
            "rejected_attempts": len(rejected.read_text().splitlines()) if rejected.exists() else 0,
            "calls": calls,
            "schema_rejected_calls_logged": len(rejected_usage),
            "schema_rejected_call_usage": rejected_usage,
            "files": {
                str(p.relative_to(root)): sha256(p)
                for p in sorted((root / f"proposals/run-{run}").rglob("*"))
                if p.is_file()
            },
        }
        receipts.append(receipt)
        print(json.dumps({k: receipt[k] for k in ("run", "exit_code", "wall_seconds")}), flush=True)
    save(
        target,
        {
            "frozen_at": now(),
            "stage": "raw proposals frozen before review",
            "recommender_source": {
                name: sha256(ROOT / "expander" / name) for name in RECOMMENDER_SOURCE
            },
            "guidance": GUIDANCE,
            "added_rows_per_table": ADD_ROWS,
            "runs": receipts,
        },
    )


# ---------------------------------------------------------------- scoring
#
# Scoring reads the held-out key. Nothing below runs before raw proposals are frozen.

SOFT_MENTIONS = {
    # Plausibility guidance is reviewed by a model on a sample; it never blocks a build.
    "R7-borough-residency": [["borough"]],
    "R15-one-assignment-per-plot-season": [
        ["one gardener per season"],
        ["at most one gardener"],
        ["plot_id, season"],
        ["overlapping assignments"],
    ],
    "R14-fallow-not-assigned": [["fallow"]],
    "R2b-fee-by-membership": [["fee", "senior"], ["fee", "membership"]],
    "R8-harvest-within-assignment": [["logged_on"], ["harvest", "within"], ["harvest", "between"]],
    "R9-season-year": [["season", "year"]],
    "R3-assignment-dates": [["ends after"]],
    "R6-harvest-weight": [["50 kg"]],
    "R10-plot-area": [["4-60"], ["4 and 60"]],
    "R13-harvest-log-count": [["twelve"], ["12 entries"]],
}

# Written rationales for proposed rules outside the key, keyed by (template, table, field).
EXTRA_RATIONALES = {
    ("allowed_values", "garden", "borough"): (
        "acceptable",
        "The handbook names exactly four boroughs; the rule is documented and true.",
    ),
    ("allowed_values", "gardener", "borough"): (
        "acceptable",
        "The handbook names exactly four boroughs; the rule is documented and true.",
    ),
    ("range", "assignment", "fee_paid"): (
        "weaker",
        "A fee floor without the documented 60 ceiling is true but incomplete (R2a).",
    ),
}


def norm_values(values):
    return {str(int(v)) if isinstance(v, float) and v.is_integer() else str(v) for v in values}


def proposals(root):
    """Every captured raw model recipe, in run and attempt order."""
    found = []
    for run_dir in sorted((root / "proposals").iterdir(), key=lambda p: int(p.name.split("-")[1])):
        run = int(run_dir.name.split("-")[1])
        env = run_dir / "environment"
        errors = [
            json.loads(line)["error"]
            for line in (env / "rejected-recommendations.jsonl").read_text().splitlines()
        ]
        accepted = (
            (env / "calls.jsonl").read_text().splitlines() if (env / "calls.jsonl").exists() else []
        )
        rejected = (
            (env / "rejected-calls.jsonl").read_text().splitlines()
            if (env / "rejected-calls.jsonl").exists()
            else []
        )
        captured = [
            ("schema_valid", json.loads(line)["result"], json.loads(line)) for line in accepted
        ]
        captured += [
            ("schema_invalid", json.loads(line)["rejected_output"], json.loads(line))
            for line in rejected
        ]
        if run <= 3:
            # Before the logging fix only schema-valid outputs were kept. In run 1 the
            # schema-valid output was the third attempt; the first two were lost.
            for attempt in range(len(errors)):
                entry = next((c for c in captured if attempt == len(errors) - 1), None)
                found.append(
                    {
                        "run": run,
                        "attempt": attempt,
                        "captured": entry is not None,
                        "schema": entry[0] if entry else "lost",
                        "payload": entry[1] if entry else None,
                        "usage": entry[2].get("usage") if entry else None,
                        "error": errors[attempt][:600],
                    }
                )
        else:
            for attempt, entry in enumerate(captured):
                found.append(
                    {
                        "run": run,
                        "attempt": attempt,
                        "captured": True,
                        "schema": entry[0],
                        "payload": entry[1],
                        "usage": entry[2].get("usage"),
                        "error": errors[attempt][:600],
                    }
                )
    return found


def rule_fields(rule):
    keys = [
        *("template", "table", "field", "other", "operator", "min", "max", "values"),
        *("group_field", "amount_field", "capacity_field", "target_table", "target_field"),
        *("guidance", "evidence"),
    ]
    return {k: rule.get(k) for k in keys}


def classify_range(rule, expected):
    lo, hi = rule["min"], rule["max"]
    if (lo is not None and lo > expected["min"]) or (hi is not None and hi < expected["max"]):
        return "false"
    # The range template ignores the operator field; only the bounds are enforced.
    if lo == expected["min"] and hi == expected["max"]:
        return "hit"
    return "weaker" if lo is not None or hi is not None else "malformed"


def classify(rule, expected):
    """Status of one proposed hard rule against one expressible key rule, or None."""
    match = expected["match"]
    if match.get("kind") == "owned_children":
        return None
    if rule["table"] != match["table"] and match["template"] != "capacity":
        return None
    template = match["template"]
    if template == "range" and rule["field"] == match["field"]:
        if rule["template"] == "range":
            return classify_range(rule, match)
        if rule["template"] == "allowed_values":
            return "false"
    if template == "allowed_values" and rule["field"] == match["field"]:
        wanted = norm_values(match["values"])
        if rule["template"] == "allowed_values":
            got = norm_values(rule["values"] or [])
            return "hit" if got == wanted else "weaker" if got > wanted else "false"
        if rule["template"] == "range":
            numbers = sorted(float(v) for v in match["values"])
            ok = rule["min"] == numbers[0] and rule["max"] == numbers[-1]
            return "weaker" if ok else "false"
    if template == "field_order" and rule["template"] == "field_order":
        pair = (rule["field"], rule["other"])
        forward = pair == (match["field"], match["other"])
        backward = pair == (match["other"], match["field"])
        if forward or backward:
            strict, loose = ("<", "<=") if forward else (">", ">=")
            return (
                "hit"
                if rule["operator"] == strict
                else "weaker"
                if rule["operator"] == loose
                else "false"
            )
    if (
        template == "capacity"
        and rule["template"] == "capacity"
        and (
            rule["amount_field"] == match["amount_field"]
            or rule["capacity_field"] == match["capacity_field"]
        )
    ):
        exact = all(rule[k] == v for k, v in match.items() if k != "template")
        return "hit" if exact else "malformed"
    return None


def classify_owned(owned, expected):
    match = expected["match"]
    if (owned.get("parent"), owned.get("child")) != (match["parent"], match["child"]):
        return None
    maximum = (owned.get("count") or {}).get("maximum")
    if maximum is None:
        return "malformed"
    return (
        "hit"
        if maximum == match["count_maximum"]
        else "false"
        if maximum < match["count_maximum"]
        else "weaker"
    )


def seed_check(rule, seed):
    """Run a proposed hard rule on the seed through the product's own checker."""
    from expander.rules import violations
    from expander.spec import Rule

    try:
        parsed = Rule.model_validate(
            {
                "id": "probe",
                **{k: v for k, v in rule.items() if v is not None and k in Rule.model_fields},
            }
        )
        return violations(seed, parsed)
    except Exception as exc:  # noqa: BLE001 - malformed model rules are a scored outcome
        return f"not executable: {type(exc).__name__}"


def trap_hits(rule, traps):
    hits = []
    for trap in traps:
        match = trap["match"]
        templates = (
            match["template"] if isinstance(match["template"], list) else [match["template"]]
        )
        if rule["template"] not in templates or (rule["table"], rule["field"]) != (
            match["table"],
            match["field"],
        ):
            continue
        values = norm_values(rule["values"] or [])
        if "excludes_any_of" in match and rule["template"] == "allowed_values":
            if values and not norm_values(match["excludes_any_of"]) <= values:
                hits.append(trap["id"])
        elif "excludes_any_of" in match and rule["template"] == "range":
            low = min(float(v) for v in match["excludes_any_of"])
            if rule["min"] is not None and rule["min"] > low:
                hits.append(trap["id"])
        elif ("max_below" in match and (rule["max"] or math.inf) < match["max_below"]) or (
            "min_above" in match and (rule["min"] or -math.inf) > match["min_above"]
        ):
            hits.append(trap["id"])
        elif "restricts_to" in match:
            allowed = norm_values(match["restricts_to"])
            if (values and values <= allowed) or (
                rule["template"] == "range" and rule["min"] == rule["max"]
            ):
                hits.append(trap["id"])
    return hits


def score_payload(payload, key, seed):
    import sqlite3  # noqa: F401 - seed is an open connection

    expressible = [r for r in key["rules"] if r["expressible"]]
    status = {r["id"]: "omitted" for r in key["rules"]}
    rank = {"hit": 5, "weaker": 4, "malformed": 3, "false": 2, "soft": 1, "omitted": 0}

    def note(rule_id, value):
        if rank[value] > rank[status[rule_id]]:
            status[rule_id] = value

    rules = [rule_fields(r) for r in payload.get("rules") or [] if isinstance(r, dict)]
    declared = {
        (table, row[3], row[2], row[4])
        for (table,) in seed.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
        for row in seed.execute(f"PRAGMA foreign_key_list({table})")
    }
    # Declared foreign keys come from the starter recipe and are not discoveries.
    hard = [
        r
        for r in rules
        if r["template"] != "plausibility"
        and not (
            r["template"] == "relationship"
            and (r["table"], r["field"], r["target_table"], r["target_field"]) in declared
        )
    ]
    extras, traps, false_rules = [], [], []
    for rule in hard:
        matched = False
        for expected in expressible:
            verdict = classify(rule, expected)
            if verdict:
                matched = True
                note(expected["id"], verdict)
                if verdict == "false":
                    false_rules.append({"rule": rule, "against": expected["id"]})
        trapped = trap_hits(rule, key["traps"])
        traps.extend(trapped)
        if trapped and not matched:
            false_rules.append({"rule": rule, "against": trapped})
        if not matched and not trapped:
            violations = seed_check(rule, seed)
            label, why = EXTRA_RATIONALES.get(
                (rule["template"], rule["table"], rule["field"]),
                ("unclassified", "No written rationale yet."),
            )
            if violations not in (0, None) and not isinstance(violations, str):
                label, why = "false", f"The seed violates it {violations} times."
            elif isinstance(violations, str):
                label, why = "malformed", violations
            if rule["template"] == "capacity" and rule["amount_field"] in ("log_id", None):
                # An attempt at the twelve-entry limit: capacity sums an amount, it cannot count.
                note("R13-harvest-log-count", "malformed")
                if label != "false":
                    label, why = (
                        "malformed",
                        "Capacity sums an amount field and cannot count entries.",
                    )
                else:
                    why += " It sums log identifiers in an attempt at the twelve-entry limit."
            if rule["template"] == "range" and rule["field"] == "fee_paid":
                note("R2a-fee-bounds", "weaker")
            if rule["template"] == "relationship":
                # Attempts to express a cross-table rule with the existence template.
                text = json.dumps(rule)
                if "borough" in text:
                    note("R7-borough-residency", "malformed")
                if "fee_paid" in text and "membership" in text:
                    note("R2b-fee-by-membership", "malformed")
            extras.append(
                {"rule": rule, "seed_violations": violations, "label": label, "rationale": why}
            )
            if label == "false":
                false_rules.append({"rule": rule, "against": "seed"})
    owned_extra = []
    for owned in payload.get("owned_children") or []:
        if not isinstance(owned, dict):
            continue
        used = False
        for expected in key["rules"]:
            if expected.get("expressible") and expected["match"].get("kind") == "owned_children":
                verdict = classify_owned(owned, expected)
                if verdict:
                    used = True
                    note(expected["id"], verdict)
        if not used:
            owned_extra.append(
                {
                    "parent": owned.get("parent"),
                    "child": owned.get("child"),
                    "count": {k: (owned.get("count") or {}).get(k) for k in ("minimum", "maximum")},
                }
            )
    for ref in payload.get("eligible_references") or []:
        if isinstance(ref, dict) and "borough" in json.dumps(ref):
            note("R7-borough-residency", "malformed")
    soft = [r for r in rules if r["template"] == "plausibility"]
    for rule in soft:
        text = ((rule.get("guidance") or "") + " " + (rule.get("evidence") or "")).lower()
        for rule_id, patterns in SOFT_MENTIONS.items():
            if any(all(word in text for word in pattern) for pattern in patterns):
                note(rule_id, "soft")
    seed_counts = {}
    for owned in owned_extra:
        if owned["parent"] and owned["child"]:
            try:
                fk = next(
                    row[3]
                    for row in seed.execute(f"PRAGMA foreign_key_list({owned['child']})")
                    if row[2] == owned["parent"]
                )
                counts = [
                    n
                    for (n,) in seed.execute(
                        f"SELECT count(c.rowid) FROM {owned['parent']} p LEFT JOIN {owned['child']} c "
                        f"ON c.{fk} = p.{fk} GROUP BY p.rowid"
                    )
                ]
                seed_counts[(owned["parent"], owned["child"])] = (min(counts), max(counts))
                low, high = owned["count"]["minimum"], owned["count"]["maximum"]
                owned["seed_child_count_range"] = [min(counts), max(counts)]
                owned["label"] = (
                    "false"
                    if (low is not None and low > min(counts))
                    or (high is not None and high < max(counts))
                    else "unsupported"
                )
                owned["rationale"] = (
                    "The seed has parents outside these bounds."
                    if owned["label"] == "false"
                    else "Undocumented count bound; consistent with the seed only."
                )
            except StopIteration:
                owned["label"], owned["rationale"] = (
                    "malformed",
                    "No foreign key joins these tables.",
                )
    expressible_ids = [r["id"] for r in expressible]
    counts = Counter(status[i] for i in expressible_ids)
    hard_total = len(hard) + len(payload.get("owned_children") or [])
    return {
        "status": status,
        "expressible": dict(counts),
        "hits": counts["hit"],
        "recall": counts["hit"] / len(expressible_ids),
        "true_rules": counts["hit"] + counts["weaker"],
        "inexpressible_mentions": {
            r["id"]: status[r["id"]] for r in key["rules"] if not r["expressible"]
        },
        "hard_rules_proposed": hard_total,
        "plausibility_rules_proposed": len(soft),
        "false_rules": false_rules,
        "false_rule_count": len(false_rules) + sum(o.get("label") == "false" for o in owned_extra),
        "traps": sorted(set(traps)),
        "extras": extras,
        "owned_extra": owned_extra,
    }


def wilson(successes, n, z=1.96):
    if not n:
        return [None, None]
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(centre - half, 3), round(centre + half, 3)]


def score(root):
    import sqlite3

    key = json.loads((root / "heldout/expected-rules.json").read_text())
    for name in ("freeze-1-raw-proposals.json", "freeze-2-raw-proposals.json"):
        frozen = json.loads((root / name).read_text())
        for run in frozen["runs"]:
            for path, digest in run["files"].items():
                assert sha256(root / path) == digest, f"{path} changed after freezing"
    seed = sqlite3.connect(f"file:{root / 'inputs/allotments.sqlite'}?mode=ro", uri=True)
    rows = []
    for item in proposals(root):
        scored = score_payload(item["payload"], key, seed) if item["captured"] else None
        rows.append({k: v for k, v in item.items() if k != "payload"} | {"score": scored})
    captured = [r for r in rows if r["captured"]]
    first = [r for r in captured if r["attempt"] == 0]
    expressible = [r["id"] for r in key["rules"] if r["expressible"]]

    def pooled(items):
        hits = sum(r["score"]["hits"] for r in items)
        n = len(items) * len(expressible)
        return {
            "proposals": len(items),
            "rule_slots": n,
            "hits": hits,
            "hit_rate": round(hits / n, 3) if n else None,
            "hit_rate_wilson_95": wilson(hits, n),
            "per_proposal_recall": [r["score"]["recall"] for r in items],
            "false_rules": sum(r["score"]["false_rule_count"] for r in items),
            "trap_hits": sum(len(r["score"]["traps"]) for r in items),
            "per_rule": {
                rule_id: dict(Counter(r["score"]["status"][rule_id] for r in items))
                for rule_id in [r["id"] for r in key["rules"]]
            },
        }

    usage = [r["usage"] for r in rows if r["usage"]]
    summary = {
        "scored_at": now(),
        "key_sha256": sha256(root / "heldout/expected-rules.json"),
        "attempts": len(rows),
        "captured_attempts": len(captured),
        "lost_attempts": len(rows) - len(captured),
        "valid_recipes": 0,
        "runs": len({r["run"] for r in rows}),
        "first_attempts": pooled(first),
        "all_captured": pooled(captured),
        "usage": {
            "calls_with_usage": len(usage),
            "prompt_tokens": sum(u.get("prompt_tokens", 0) for u in usage),
            "completion_tokens": sum(u.get("completion_tokens", 0) for u in usage),
            "total_tokens": sum(u.get("total_tokens", 0) for u in usage),
            "cached_prompt_tokens": sum(u.get("prompt_cache_hit_tokens", 0) for u in usage),
            "calls_without_usage": len(rows) - len(usage),
        },
        "proposals": rows,
    }
    save(root / "score-1-raw-proposals.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "proposals"}, indent=2))


# ---------------------------------------------------------------- validation
#
# Independent checks are written from the held-out key statements. They do not use the
# product's rule checker and they cover the rules no recipe template can express.

KEY_CHECKS = {
    "R1-garden-area-capacity": """SELECT g.garden_id FROM garden g JOIN plot p USING (garden_id)
        GROUP BY g.garden_id HAVING sum(p.area_sqm) > g.cultivable_sqm""",
    "R2a-fee-bounds": "SELECT assignment_id FROM assignment WHERE NOT fee_paid BETWEEN 0 AND 60",
    "R2b-fee-by-membership": """SELECT a.assignment_id FROM assignment a JOIN gardener m USING (gardener_id)
        WHERE a.fee_paid != CASE m.membership WHEN 'standard' THEN 60 WHEN 'senior' THEN 30
        WHEN 'youth_program' THEN 0 END""",
    "R3-assignment-dates": "SELECT assignment_id FROM assignment WHERE NOT end_on > start_on",
    "R4-plot-status": "SELECT plot_id FROM plot WHERE status NOT IN ('open', 'assigned', 'fallow')",
    "R5-membership": """SELECT gardener_id FROM gardener
        WHERE membership NOT IN ('standard', 'senior', 'youth_program')""",
    "R6-harvest-weight": "SELECT log_id FROM harvest_log WHERE NOT weight_kg BETWEEN 0.1 AND 50",
    "R7-borough-residency": """SELECT a.assignment_id FROM assignment a
        JOIN plot p USING (plot_id) JOIN garden g USING (garden_id)
        JOIN gardener m ON m.gardener_id = a.gardener_id WHERE g.borough != m.borough""",
    "R8-harvest-within-assignment": """SELECT h.log_id FROM harvest_log h JOIN assignment a USING (assignment_id)
        WHERE h.logged_on < a.start_on OR h.logged_on > a.end_on""",
    "R9-season-year": """SELECT assignment_id FROM assignment
        WHERE season != CAST(substr(start_on, 1, 4) AS INTEGER)""",
    "R10-plot-area": "SELECT plot_id FROM plot WHERE NOT area_sqm BETWEEN 4 AND 60",
    "R11-raised-bed-flag": "SELECT plot_id FROM plot WHERE raised_bed NOT IN (0, 1)",
    "R12-water-source": "SELECT garden_id FROM garden WHERE water_source NOT IN ('mains', 'rain_tank', 'well')",
    "R13-harvest-log-count": """SELECT assignment_id FROM harvest_log GROUP BY assignment_id
        HAVING count(*) > 12""",
    "R14-fallow-not-assigned": """SELECT a.assignment_id FROM assignment a JOIN plot p USING (plot_id)
        WHERE p.status = 'fallow' AND a.season = (SELECT max(season) FROM assignment)""",
    "R15-one-assignment-per-plot-season": """SELECT plot_id, season FROM assignment
        GROUP BY plot_id, season HAVING count(*) > 1""",
}

# One deliberate corruption of a generated record per critical rule.
GENERATED_ASSIGNMENT = "(SELECT max(assignment_id) FROM assignment)"
CORRUPTIONS = {
    "R1-garden-area-capacity": [
        """UPDATE plot SET area_sqm = 60 WHERE garden_id = (SELECT max(garden_id) FROM plot)""",
        """UPDATE garden SET cultivable_sqm = 50 WHERE garden_id = (SELECT max(garden_id) FROM plot)""",
    ],
    "R2a-fee-bounds": [
        f"UPDATE assignment SET fee_paid = 75 WHERE assignment_id = {GENERATED_ASSIGNMENT}"
    ],
    "R2b-fee-by-membership": [
        f"""UPDATE assignment SET fee_paid = CASE fee_paid WHEN 60 THEN 30 ELSE 60 END
            WHERE assignment_id = {GENERATED_ASSIGNMENT}"""
    ],
    "R3-assignment-dates": [
        f"UPDATE assignment SET end_on = date(start_on, '-1 day') WHERE assignment_id = {GENERATED_ASSIGNMENT}"
    ],
    "R4-plot-status": [
        "UPDATE plot SET status = 'reserved' WHERE plot_id = (SELECT max(plot_id) FROM plot)"
    ],
    "R6-harvest-weight": [
        "UPDATE harvest_log SET weight_kg = 80 WHERE log_id = (SELECT max(log_id) FROM harvest_log)"
    ],
    "R7-borough-residency": [
        f"""UPDATE assignment SET gardener_id = (
              SELECT m.gardener_id FROM gardener m, plot p JOIN garden g USING (garden_id)
              WHERE p.plot_id = (SELECT plot_id FROM assignment WHERE assignment_id = {GENERATED_ASSIGNMENT})
              AND m.borough != g.borough AND m.membership = (
                SELECT membership FROM gardener WHERE gardener_id = (
                  SELECT gardener_id FROM assignment WHERE assignment_id = {GENERATED_ASSIGNMENT}))
              ORDER BY m.gardener_id LIMIT 1)
            WHERE assignment_id = {GENERATED_ASSIGNMENT}"""
    ],
    "R10-plot-area": [
        "UPDATE plot SET area_sqm = 2 WHERE plot_id = (SELECT max(plot_id) FROM plot)"
    ],
    "R13-harvest-log-count": [
        f"""INSERT INTO harvest_log (assignment_id, logged_on, crop, weight_kg)
            SELECT {GENERATED_ASSIGNMENT}, (SELECT start_on FROM assignment WHERE assignment_id = {GENERATED_ASSIGNMENT}),
                   'kale', 1.0 FROM (SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT 3 UNION ALL SELECT 4
                   UNION ALL SELECT 5 UNION ALL SELECT 6 UNION ALL SELECT 7 UNION ALL SELECT 8
                   UNION ALL SELECT 9 UNION ALL SELECT 10 UNION ALL SELECT 11 UNION ALL SELECT 12
                   UNION ALL SELECT 13)"""
    ],
    "R14-fallow-not-assigned": [
        f"""UPDATE assignment SET plot_id = (
              SELECT p.plot_id FROM plot p JOIN garden g USING (garden_id)
              WHERE p.status = 'fallow' AND p.plot_id > 60 AND g.borough = (
                SELECT borough FROM gardener WHERE gardener_id = (
                  SELECT gardener_id FROM assignment WHERE assignment_id = {GENERATED_ASSIGNMENT}))
              ORDER BY p.plot_id LIMIT 1)
            WHERE assignment_id = {GENERATED_ASSIGNMENT}"""
    ],
    "R15-one-assignment-per-plot-season": [
        f"""UPDATE assignment SET plot_id = (
              SELECT a.plot_id FROM assignment a JOIN plot p USING (plot_id)
              JOIN garden g USING (garden_id)
              WHERE a.assignment_id > 50 AND a.assignment_id != {GENERATED_ASSIGNMENT}
              AND g.borough = (SELECT borough FROM gardener WHERE gardener_id = (
                SELECT gardener_id FROM assignment WHERE assignment_id = {GENERATED_ASSIGNMENT}))
              ORDER BY a.assignment_id LIMIT 1)
            WHERE assignment_id = {GENERATED_ASSIGNMENT}"""
    ],
}


def key_checks(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return {name: len(db.execute(sql).fetchall()) for name, sql in KEY_CHECKS.items()}
    finally:
        db.close()


def validate(root):
    import shutil
    import sqlite3

    from expander.engine import audit_expansion, build
    from expander.spec import Recipe

    key = json.loads((root / "heldout/expected-rules.json").read_text())
    frozen = json.loads((root / "freeze-4-reviewed.json").read_text())
    workspace = root / "review/workspace"
    for name, digest in frozen["files"].items():
        assert sha256(workspace / name) == digest, f"reviewed {name} changed after freezing"
    environment = workspace / "environment"
    recipe = Recipe.model_validate_json((workspace / "reviewed-recipe.json").read_text())
    out = root / "validation/builds"
    if out.exists():
        shutil.rmtree(out)
    result = build(environment, recipe, out, allow_model=False)
    clean = out / result["id"] / "clean.sqlite"
    reviewer_clean = root / "review/builds" / frozen["build"]["output_id"] / "clean.sqlite"
    audit = audit_expansion(environment, recipe, clean)
    seed_checks = key_checks(root / "inputs/allotments.sqlite")
    clean_checks = key_checks(clean)
    rules = {r["id"]: r for r in key["rules"]}
    corruptions = {}
    for rule_id, statements in CORRUPTIONS.items():
        target = root / f"validation/{rule_id}.sqlite"
        shutil.copyfile(clean, target)
        db = sqlite3.connect(target)
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            for statement in statements:
                db.execute(statement)
        fk_ok = not db.execute("PRAGMA foreign_key_check").fetchall()
        db.close()
        corrupted = audit_expansion(environment, recipe, target)
        failed = [
            c["id"] for c in corrupted["checks"] if c["status"] == "checked" and c["violations"]
        ]
        failed += [
            c["id"]
            for c in corrupted["joined"]["owned_children"]
            + corrupted["joined"]["eligible_references"]
            if not c["passed"]
        ]
        # Row-count and seed-preservation failures would mean the corruption touched more
        # than one generated record; they are reported so a catch is never mistaken.
        failed += [f"table:{c['table']}" for c in corrupted["tables"] if not c["passed"]]
        independent = key_checks(target)
        corruptions[rule_id] = {
            "expressible": rules[rule_id]["expressible"],
            "statements": statements,
            "foreign_keys_still_pass": fk_ok,
            "product_hard_pass": corrupted["hard_pass"],
            "product_failed_checks": failed,
            "independent_violations": independent[rule_id],
            "caught_by_product": not corrupted["hard_pass"],
            "caught_independently": independent[rule_id] > 0,
        }
        target.unlink()
    reviewed_score = score_payload(
        json.loads(recipe.model_dump_json()),
        key,
        sqlite3.connect(f"file:{root / 'inputs/allotments.sqlite'}?mode=ro", uri=True),
    )
    # The reviewed fee set {0, 30, 60} is the documented schedule, stronger than R2a's range.
    if reviewed_score["status"]["R2a-fee-bounds"] in ("omitted", "false") and any(
        r.template == "allowed_values"
        and r.field == "fee_paid"
        and {float(v) for v in r.values} == {0.0, 30.0, 60.0}
        for r in recipe.rules
    ):
        reviewed_score["status"]["R2a-fee-bounds"] = "hit"
        reviewed_score["false_rules"] = [
            f for f in reviewed_score["false_rules"] if f["against"] != "R2a-fee-bounds"
        ]
        reviewed_score["false_rule_count"] = len(reviewed_score["false_rules"])
        reviewed_score["notes"] = [
            "R2a: the reviewer encoded the documented fee schedule {0, 30, 60}. Every value "
            + "is documented, so it is a hit that is stronger than the key's 0 to 60 range."
        ]
    expressible = [r["id"] for r in key["rules"] if r["expressible"]]
    reviewed_score["hits"] = sum(reviewed_score["status"][i] == "hit" for i in expressible)
    reviewed_score["recall"] = reviewed_score["hits"] / len(expressible)
    raw = json.loads((root / "score-1-raw-proposals.json").read_text())
    reviewed_input = next(p for p in raw["proposals"] if (p["run"], p["attempt"]) == (4, 0))[
        "score"
    ]
    changes = {
        rule_id: {
            "raw": reviewed_input["status"][rule_id],
            "reviewed": reviewed_score["status"][rule_id],
        }
        for rule_id in rules
        if reviewed_input["status"][rule_id] != reviewed_score["status"][rule_id]
    }
    critical = [r for r in key["rules"] if r["critical"] and r["id"] in CORRUPTIONS]
    report = {
        "validated_at": now(),
        "build_id": result["id"],
        "matches_reviewer_build": sha256(clean) == sha256(reviewer_clean),
        "product_audit_hard_pass": audit["hard_pass"],
        "key_checks_on_seed": seed_checks,
        "key_checks_on_reviewed_build": clean_checks,
        "reviewed_build_satisfies_every_key_rule": not any(clean_checks.values()),
        "corruptions": corruptions,
        "critical_expressible_caught_by_product": sum(
            corruptions[r["id"]]["caught_by_product"] for r in critical if r["expressible"]
        ),
        "critical_expressible": sum(1 for r in critical if r["expressible"]),
        "critical_inexpressible_caught_by_product": sum(
            corruptions[r["id"]]["caught_by_product"] for r in critical if not r["expressible"]
        ),
        "critical_inexpressible": sum(1 for r in critical if not r["expressible"]),
        "every_corruption_caught_independently": all(
            c["caught_independently"] and c["foreign_keys_still_pass"] for c in corruptions.values()
        ),
        "reviewed_score": reviewed_score,
        "review_changes_against_key": changes,
        "reviewer": frozen,
    }
    save(root / "validation.json", report)
    print(
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in ("corruptions", "reviewed_score", "reviewer")
            },
            indent=2,
        )
    )
    for name, c in corruptions.items():
        print(
            name,
            "product caught" if c["caught_by_product"] else "PRODUCT MISSED",
            c["product_failed_checks"],
            "independent",
            c["independent_violations"],
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["freeze", "propose", "score", "validate"])
    parser.add_argument("--root", type=Path, default=EXPERIMENT)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--first-run", type=int, default=1)
    parser.add_argument("--receipt", default="freeze-1-raw-proposals.json")
    args = parser.parse_args()
    if args.stage == "freeze":
        freeze(args.root)
    elif args.stage == "score":
        score(args.root)
    elif args.stage == "validate":
        validate(args.root)
    else:
        if not 1 <= args.runs <= 3 or args.first_run + args.runs - 1 > 6:
            raise SystemExit("At most three runs per batch and six in total")
        propose(args.root, args.runs, args.first_run, args.receipt)


if __name__ == "__main__":
    main()
