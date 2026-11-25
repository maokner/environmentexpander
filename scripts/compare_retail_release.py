"""At most two live gateway calls comparing full order writing with deterministic assembly.

Customers, catalog, policy and common acceptance checks are fixed across arms.
This measures order assembly under supplied rules, not autonomous rule discovery.
"""

import argparse
import copy
import json
import os
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, build_opener

from expander.config import load_project_env
from expander.gateway import NoRedirects
from expander.tau_expansion import audit, components, merge, save

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "runs/release-20261118/comparison"
CHECKOUT = ROOT / "runs/tau2-upstream"


def main():
    if (OUT / "measurement.json").exists():
        raise ValueError("Comparison receipt exists; use a fresh release directory for paid reruns")
    OUT.mkdir(exist_ok=True)
    source = OUT.parent / "retail"
    original = json.loads((source / "original.json").read_text())
    new = json.loads((source / "additions.json").read_text())
    users = dict(list(new["users"].items())[:5])
    variants = [
        {
            "product_id": pid,
            "item_id": v["item_id"],
            "name": p["name"],
            "price": v["price"],
            "options": v["options"],
        }
        for pid, p in original["products"].items()
        for v in p["variants"].values()
        if v["available"]
    ][:20]
    hybrid = {}
    for i, (uid, u) in enumerate(users.items()):
        u["orders"] = []
        for j in range(2):
            oid = f"#COMPARE{i:02d}{j}"
            u["orders"].append(oid)
            items = [copy.deepcopy(variants[(i * 2 + j) % len(variants)])]
            hybrid[oid] = {
                "order_id": oid,
                "user_id": uid,
                "address": u["address"],
                "items": items,
                "status": "pending",
                "fulfillments": [],
                "payment_history": [
                    {
                        "transaction_type": "payment",
                        "amount": round(sum(x["price"] for x in items), 2),
                        "payment_method_id": next(iter(u["payment_methods"])),
                    }
                ],
            }
    model, toolkit = components("retail", CHECKOUT)

    def accept(orders):
        additions = {"users": users, "products": {}, "orders": orders}
        assert set(orders) == {o for u in users.values() for o in u["orders"]}
        assert all(o["status"] == "pending" and len(o["items"]) == 1 for o in orders.values())
        state = merge(original, additions)
        checked = model.model_validate(state)
        check = audit(original, additions, "retail", unique_baskets=False)
        assert check["passed"], check
        tools = toolkit(checked)
        for oid in orders:
            assert tools.get_order_details(oid).order_id == oid
        return {
            "accepted_orders": len(orders),
            "schema": True,
            "semantic_audit": check,
            "native_reads": len(orders),
        }

    started = time.perf_counter()
    h = accept(hybrid)
    h.update(
        seconds=time.perf_counter() - started,
        live_calls=0,
        prompt_tokens=0,
        completion_tokens=0,
        cache_tokens=0,
        retry_tokens=0,
        measured_charge_usd=0,
    )
    save(OUT / "hybrid-orders.json", hybrid)
    prompt = (
        'Write exactly 10 new complete native tau2 retail orders in a JSON object {"orders":{order_id:order}}. Use each supplied user.orders ID exactly once and link it to that user. All orders pending; one item per order selected from supplied available variants. Copy item name, product_id, item_id, price, options exactly. Copy user address. Empty fulfillments. One payment_history transaction with transaction_type payment, amount equal to item price and a payment_method_id owned by that user. Order fields: order_id,user_id,address,items,status,fulfillments,payment_history. Vary selected variants. Rules are supplied and identical for both experiment arms. Customers and IDs are fixed, so this isolates complete order writing versus programmatic order assembly.\n'
        + json.dumps({"users": users, "variants": variants})
    )
    save(
        OUT / "configuration.json",
        {
            "seed": 20261118,
            "orders": 10,
            "users": users,
            "variants": variants,
            "max_live_calls": 2,
            "max_output_tokens_per_call": 8192,
            "prompt": prompt,
            "acceptance": "same upstream schema, ownership/catalog/finance audit and native reads; pending, one item per order",
            "limits": "Supplied rules and fixed customers/IDs. Small batch; no rule discovery, broad quality or full-pipeline superiority claim.",
        },
    )
    load_project_env()
    calls = []
    result = None
    for attempt in range(2):
        started = time.perf_counter()
        body = {
            "model": os.environ.get("EXPANDER_GATEWAY_MODEL", "deepseek-flash"),
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 8192,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "thinking": {"type": "disabled"},
        }
        request = Request(
            os.environ["EXPANDER_GATEWAY_BASE_URL"].rstrip("/") + "/chat/completions",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + os.environ["EXPANDER_GATEWAY_API_KEY"],
                "Content-Type": "application/json",
            },
            method="POST",
        )
        call = {"attempt": attempt + 1, "seconds": None, "usage": None, "measured_charge_usd": None}
        try:
            with build_opener(NoRedirects()).open(request, timeout=180) as r:
                envelope = json.loads(r.read(2_000_001))
            call.update(
                usage=envelope.get("usage"),
                model=envelope.get("model"),
                measured_charge_usd=envelope.get("cost_usd", envelope.get("total_cost_usd")),
            )
            choice = envelope["choices"][0]
            call["finish_reason"] = choice.get("finish_reason")
            content = choice["message"]["content"]
            (OUT / f"attempt-{attempt + 1}.txt").write_text(content)
            assert choice.get("finish_reason") == "stop"
            orders = json.loads(content)["orders"]
            result = accept(orders)
            save(OUT / "model-orders.json", orders)
            call["accepted"] = True
        except (
            ValueError,
            AssertionError,
            KeyError,
            TypeError,
            URLError,
            TimeoutError,
            OSError,
        ) as exc:
            call.update(accepted=False, error=str(exc)[:1500])
            prompt += (
                "\nPrevious validation failed: "
                + str(exc)[:1500]
                + ". Return a corrected complete object."
            )
        call["seconds"] = time.perf_counter() - started
        calls.append(call)
        save(OUT / "calls.json", calls)
        if result:
            break
    usage_keys = {k for c in calls for k in (c["usage"] or {})}
    totals = {
        k: sum(
            c["usage"].get(k, 0)
            for c in calls
            if c["usage"] and isinstance(c["usage"].get(k), (int, float))
        )
        for k in usage_keys
        if all(not c["usage"] or isinstance(c["usage"].get(k, 0), (int, float)) for c in calls)
    }
    summary = {
        "hybrid": h,
        "model": result,
        "calls": len(calls),
        "usage_totals": totals,
        "raw_usage": [c["usage"] for c in calls],
        "retry_usage": [c["usage"] for c in calls if not c["accepted"]],
        "missing_usage_calls": sum(c["usage"] is None for c in calls),
        "measured_charge_usd": sum(c["measured_charge_usd"] for c in calls)
        if all(c["measured_charge_usd"] is not None for c in calls)
        else None,
        "per_accepted_order": {k: v / result["accepted_orders"] for k, v in totals.items()}
        if result
        else None,
        "billing_note": "Gateway usage is measured. Dollar charges are unknown unless returned explicitly. No extrapolation to deterministic scale run. Failed calls included. Provider cache fields preserved in raw_usage.",
    }
    save(OUT / "measurement.json", summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=OUT.parent)
    parser.add_argument("--checkout", type=Path, default=CHECKOUT)
    args = parser.parse_args()
    OUT, CHECKOUT = args.release.resolve() / "comparison", args.checkout.resolve()
    main()
