"""Validated learner data, GRPO advantages, masks, and numerical loss diagnostics."""

import math
from collections import defaultdict

from pydantic import ConfigDict, Field, model_validator

from expander.spec import Model


class TokenData(Model):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    prompt_ids: list[int] = Field(min_length=1)
    response_ids: list[int] = Field(min_length=1)
    response_mask: list[int] = Field(min_length=1)
    rollout_logprobs: list[float] = Field(min_length=1)
    policy_revision: str = Field(min_length=1)
    tokenizer_hash: str = Field(min_length=1)

    @model_validator(mode="after")
    def aligned(self):
        n = len(self.response_ids)
        if len(self.response_mask) != n or len(self.rollout_logprobs) != n:
            raise ValueError("Generated IDs, masks and behavior log probabilities must align")
        if any(token < 0 for token in self.prompt_ids + self.response_ids):
            raise ValueError("Token IDs must be nonnegative")
        if any(bit not in (0, 1) for bit in self.response_mask) or not any(self.response_mask):
            raise ValueError("Response mask must contain active generated tokens")
        if any(value > 1e-6 for value in self.rollout_logprobs):
            raise ValueError("Log probabilities cannot be positive")
        return self


def grpo_groups(records, *, require_train=True):
    groups = defaultdict(list)
    for row in records:
        if row["policy_source"] != "learner" or not row.get("eligible_for_rl"):
            raise ValueError(
                "GRPO requires actual learner samples; teacher/scripted traces are not on-policy"
            )
        if require_train and row["split"] != "train":
            raise ValueError("Only training-split rollouts may enter learner batches")
        groups[row["group_id"]].append(row)
    output = []
    for group_id, rows in groups.items():
        if len(rows) < 2:
            raise ValueError("GRPO needs at least two completions per task group")
        if len({(r["task_id"], r["metrics"]["initial_state_hash"], r["mode"]) for r in rows}) != 1:
            raise ValueError(
                "GRPO group members must share task, initial state and action interface"
            )
        if len({r["behavior_policy_revision"] for r in rows}) != 1:
            raise ValueError("GRPO group mixes behavior-policy revisions")
        if len({r["rollout_id"] for r in rows}) != len(rows):
            raise ValueError("GRPO group repeats a rollout")
        if (
            len(
                {
                    repr((r.get("task_spec_sha256"), r.get("config"), r.get("protocol")))
                    for r in rows
                }
            )
            != 1
        ):
            raise ValueError("GRPO group mixes task, reward or action protocol definitions")
        if any(r["reward"] is None or not math.isfinite(r["reward"]) for r in rows):
            raise ValueError("GRPO needs finite completed rewards")
        rewards = [r["reward"] for r in rows]
        mean = sum(rewards) / len(rewards)
        std = math.sqrt(sum((r - mean) ** 2 for r in rewards) / len(rewards))
        sequences = []
        for row in rows:
            advantage = (row["reward"] - mean) / (std + 1e-8)
            for step in row["policy_samples"]:
                data = TokenData.model_validate(step["token_data"])
                if data.policy_revision != row["behavior_policy_revision"]:
                    raise ValueError("Per-turn behavior policy differs from the episode")
                p = len(data.prompt_ids)
                sequences.append(
                    {
                        "rollout_id": row["rollout_id"],
                        "input_ids": data.prompt_ids + data.response_ids,
                        "attention_mask": [1] * (p + len(data.response_ids)),
                        "loss_mask": [0] * p + data.response_mask,
                        "old_logprobs": [0.0] * p + data.rollout_logprobs,
                        "advantage": advantage,
                        "tokenizer_hash": data.tokenizer_hash,
                    }
                )
        if len({s["tokenizer_hash"] for s in sequences}) != 1:
            raise ValueError("GRPO group mixes tokenizers")
        output.append(
            {
                "group_id": group_id,
                "mean_reward": mean,
                "reward_std": std,
                "learning_signal": std > 0,
                "sequences": sequences,
            }
        )
    return output


def sft_labels(input_ids, assistant_mask, attention_mask=None):
    if len(input_ids) != len(assistant_mask) or (
        attention_mask is not None and len(attention_mask) != len(input_ids)
    ):
        raise ValueError("SFT IDs and token masks must align")
    if any(bit not in (0, 1) for bit in assistant_mask + (attention_mask or [])):
        raise ValueError("SFT masks must be binary")
    attention_mask = attention_mask or [1] * len(input_ids)
    return [
        token if assistant and active else -100
        for token, assistant, active in zip(input_ids, assistant_mask, attention_mask, strict=True)
    ]


def clipped_objective_statistics(new_logprobs, old_logprobs, advantages, mask, epsilon=0.2):
    """CPU numerical reference; a learner computes the differentiable equivalent."""
    if (
        not (len(new_logprobs) == len(old_logprobs) == len(advantages) == len(mask))
        or not 0 < epsilon < 1
    ):
        raise ValueError("Loss inputs must align and epsilon must be between zero and one")
    if any(bit not in (0, 1) for bit in mask):
        raise ValueError("Loss mask must be binary")
    active = [
        (new, old, adv)
        for new, old, adv, bit in zip(new_logprobs, old_logprobs, advantages, mask, strict=True)
        if bit
    ]
    if not active:
        raise ValueError("No generated tokens in loss batch")
    losses = []
    kl = []
    clipped = []
    for new, old, adv in active:
        if not all(math.isfinite(v) for v in (new, old, adv)):
            raise ValueError("Nonfinite loss inputs")
        try:
            ratio = math.exp(new - old)
        except OverflowError:
            raise ValueError("Importance ratio exceeded finite range") from None
        clipped_ratio = max(1 - epsilon, min(1 + epsilon, ratio))
        losses.append(-min(ratio * adv, clipped_ratio * adv))
        kl.append(ratio - 1 - (new - old))
        clipped.append(abs(ratio - 1) > epsilon)
    return {
        "policy_loss": sum(losses) / len(losses),
        "approx_kl": sum(kl) / len(kl),
        "clip_fraction": sum(clipped) / len(clipped),
        "generated_token_count": len(active),
    }
