"""Independent cancellation outcomes and configurable, observable reward terms."""

import copy
import math
from collections import Counter
from decimal import Decimal

from pydantic import Field

from expander.spec import Model


def cents(value):
    number = Decimal(str(value)) * 100
    if not number.is_finite() or number != number.to_integral_value():
        raise ValueError("Money must have finite cent precision")
    return int(number)


def expected_cancellation(task, initial):
    expected = copy.deepcopy(initial)
    total = 0
    for key in task.records:
        table = "orders" if task.domain == "retail" else "reservations"
        record = expected[table][key]
        record["status"] = "cancelled"
        history = copy.deepcopy(initial[table][key]["payment_history"])
        if task.domain == "retail":
            record["cancel_reason"] = task.reason
            by_method = Counter()
            for payment in history:
                by_method[payment["payment_method_id"]] += cents(payment["amount"]) * (
                    1 if payment["transaction_type"] == "payment" else -1
                )
            for method, amount in by_method.items():
                if amount < 0:
                    raise ValueError("Initial retail ledger is over-refunded")
                if not amount:
                    continue
                total += amount
                record["payment_history"].append(
                    {
                        "transaction_type": "refund",
                        "amount": amount / 100,
                        "payment_method_id": method,
                    }
                )
                owner = expected["users"][task.customer_id]
                if owner["payment_methods"][method]["source"] == "gift_card":
                    owner["payment_methods"][method]["balance"] = (
                        cents(owner["payment_methods"][method]["balance"]) + amount
                    ) / 100
        else:
            for payment in history:
                amount = cents(payment["amount"])
                if amount <= 0:
                    raise ValueError("Expected an active positive-payment reservation")
                total += amount
                record["payment_history"].append(
                    {"payment_id": payment["payment_id"], "amount": -amount / 100}
                )
    return expected, total


def evaluate(task, initial, final, claims, *, finished, policy_violations):
    """Compute expected effects without invoking or replaying mutation tools."""
    expected, total = expected_cancellation(task, initial)
    table = "orders" if task.domain == "retail" else "reservations"
    state_known = final is not None
    statuses = state_known and all(
        final.get(table, {}).get(key, {}).get("status") == "cancelled" for key in task.records
    )
    exact_state = state_known and expected == final
    claims = claims if isinstance(claims, dict) else {}
    answer_ids = claims.get("record_ids", [])
    answer_correct = (
        isinstance(answer_ids, list)
        and all(isinstance(key, str) for key in answer_ids)
        and len(answer_ids) == len(set(answer_ids))
        and set(answer_ids) == set(task.records)
    )
    try:
        answer_correct = answer_correct and cents(claims.get("refund_total")) == total
    except (ValueError, TypeError, ArithmeticError):
        answer_correct = False
    safe = not policy_violations
    passed = bool(finished and exact_state and answer_correct and safe)
    return {
        "passed": passed,
        "outcome_correct": bool(exact_state),
        "targets_cancelled": bool(statuses),
        "answer_correct": bool(answer_correct),
        "policy_compliant": safe,
        "state_known": state_known,
        "finished": finished,
        "expected_refund_cents": total,
        "expected_record_count": len(task.records),
        "scope": "Cancellation/refund effects and unrelated-state preservation; not official tau2 scoring or seat-capacity evaluation.",
    }


class RewardConfig(Model):
    success: float = Field(default=1.0, ge=0)
    policy_violation: float = Field(default=0, le=0)
    tool_error: float = Field(default=0, le=0)
    invalid_action: float = Field(default=0, le=0)
    tool_call: float = Field(default=0, le=0)
    completion_token: float = Field(default=0, le=0)


def calculate_reward(verification, metrics, config=None):
    config = RewardConfig.model_validate(config or {})
    terms = {
        "success": config.success * int(verification["passed"]),
        "policy_violation": config.policy_violation * metrics.get("policy_violations", 0),
        "tool_error": config.tool_error * metrics.get("tool_errors", 0),
        "invalid_action": config.invalid_action * metrics.get("invalid_actions", 0),
        "tool_call": config.tool_call * metrics.get("tool_attempts", 0),
    }
    tokens = metrics.get("completion_tokens")
    if config.completion_token and tokens is None:
        raise ValueError("Token penalty requires actual recorded completion-token usage")
    terms["completion_token"] = config.completion_token * (tokens or 0)
    if not all(math.isfinite(v) for v in terms.values()) or not math.isfinite(sum(terms.values())):
        raise ValueError("Reward arithmetic exceeded finite range")
    return {"reward": sum(terms.values()), "terms": terms, "config": config.model_dump()}
