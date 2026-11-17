"""Run arbitrary Policy implementations and persist every action and outcome."""

import hashlib
import json
import sqlite3
import time
import uuid
from pathlib import Path

from expander.environment import WorkerError
from expander.snapshots import file_hash

from .batches import TokenData, grpo_groups
from .episode import TrainingEpisode
from .policies import GatewayPolicy, ScriptedPolicy
from .store import RolloutStore
from .tasks import load_tasks

TRAINING_SOURCE_HASHES = {p.name: file_hash(p) for p in Path(__file__).parent.glob("*.py")}


def run_episode(
    task,
    checkout,
    *,
    python,
    mode,
    policy=None,
    control="reference",
    reward_config=None,
    store,
    run_id,
    group_id,
    member=0,
):
    rollout_id = uuid.uuid4().hex
    episode = TrainingEpisode(task, checkout, python=python, mode=mode, reward_config=reward_config)
    try:
        episode.reset()
        actor = policy or ScriptedPolicy(task, episode._initial, mode, control)
        store.start_episode(
            rollout_id, run_id, task, group_id, member, mode, actor.policy_id, actor.source
        )
        samples = []
        error = None
        index = 0
        policy_seconds = 0.0
        while not episode._done:
            sample_returned = False
            try:
                messages = episode.messages()
                started = time.perf_counter()
                try:
                    sample = actor.sample(messages, seed=task.seed + member * 100000 + index)
                    sample_returned = True
                finally:
                    policy_seconds += time.perf_counter() - started
                episode.record_policy_usage(sample.usage)
                if sample.action is not None and json.loads(sample.text) != sample.action:
                    raise ValueError("Policy action must match the sampled JSON text")
                token_data = (
                    TokenData.model_validate(sample.token_data).model_dump()
                    if sample.token_data is not None
                    else None
                )
                reply = episode.step(sample.action, assistant_text=sample.text)
                record = {
                    "action": reply["step"]["action"],
                    "assistant_text": reply["step"]["assistant_text"],
                    "usage": sample.usage,
                    "model_id": sample.model_id,
                    "generation_settings": sample.generation_settings,
                    "token_data": token_data,
                    "policy_seconds": sample.latency_seconds,
                    "prompt_sha256": hashlib.sha256(
                        json.dumps(messages, sort_keys=True).encode()
                    ).hexdigest(),
                }
                samples.append(record)
                store.step(rollout_id, index, {"policy": record, **reply["step"]})
                index += 1
            except (ValueError, TypeError, RuntimeError, TimeoutError, WorkerError) as exc:
                if not sample_returned:
                    episode.record_policy_usage(None)
                error = f"{type(exc).__name__}: {str(exc)[:1500]}"
                episode.abort("policy_backend_or_sample_error")
                break
        result = episode.result()
        result["metrics"]["policy_seconds"] = policy_seconds
        revisions = {
            s["token_data"]["policy_revision"] for s in samples if s["token_data"] is not None
        }
        eligible = (
            actor.source == "learner"
            and len(revisions) == 1
            and samples
            and all(s["token_data"] is not None for s in samples)
            and error is None
            and result["reward"] is not None
        )
        result.update(
            {
                "schema_version": "environmentexpander.rollout/v1",
                "rollout_id": rollout_id,
                "run_id": run_id,
                "group_id": group_id,
                "group_member": member,
                "policy_id": actor.policy_id,
                "policy_source": actor.source,
                "policy_samples": samples,
                "policy_error": error,
                "eligible_for_rl": bool(eligible),
                "behavior_policy_revision": next(iter(revisions)) if len(revisions) == 1 else None,
                "protocol": "json_action_v1",
                "task_spec_sha256": hashlib.sha256(task.model_dump_json().encode()).hexdigest(),
                "training_source_hashes": TRAINING_SOURCE_HASHES.copy(),
            }
        )
        store.finish(rollout_id, result)
        return result
    finally:
        episode.close()


def run_suite(
    tasks_path,
    checkout,
    output,
    *,
    python,
    modes=("direct",),
    policy="scripted",
    control="reference",
    members=1,
    limit=None,
    reward_config=None,
):
    tasks = load_tasks(tasks_path)
    if (
        policy not in {"scripted", "gateway"}
        or not modes
        or any(m not in {"direct", "ptc"} for m in modes)
    ):
        raise ValueError("Choose a supported policy and at least one action mode")
    if limit is not None and limit < 1:
        raise ValueError("Task limit must be positive")
    if limit is not None:
        tasks = tasks[:limit]
    if not tasks or not 1 <= members <= 64:
        raise ValueError("Provide tasks and 1-64 group members")
    run_id = uuid.uuid4().hex
    with RolloutStore(output) as store:
        store.start_run(
            run_id,
            {
                "tasks_file_sha256": hashlib.sha256(Path(tasks_path).read_bytes()).hexdigest(),
                "policy": policy,
                "control": control,
                "modes": list(modes),
                "members": members,
                "reward_config": reward_config or {},
            },
        )
        for task in tasks:
            for mode in modes:
                group_id = hashlib.sha256(f"{run_id}/{task.task_id}/{mode}".encode()).hexdigest()[
                    :24
                ]
                for member in range(members):
                    actor = GatewayPolicy() if policy == "gateway" else None
                    result = run_episode(
                        task,
                        checkout,
                        python=python,
                        mode=mode,
                        policy=actor,
                        control=control,
                        reward_config=reward_config,
                        store=store,
                        run_id=run_id,
                        group_id=group_id,
                        member=member,
                    )
                    print(
                        f"{task.domain}/{mode} {task.task_id}: reward={result['reward']}, success={result['verification']['passed']}",
                        flush=True,
                    )
                    store.summary()
        return store.summary()


def collect_group(
    task, checkout, *, policy, python, mode, store, run_id, members=4, reward_config=None
):
    """Collect one same-checkpoint learner group for an external trainer."""
    if policy.source != "learner" or task.split != "train":
        raise ValueError("Learner groups require a learner policy and a training-split task")
    if type(members) is not int or not 2 <= members <= 64:
        raise ValueError("Provide 2-64 learner group members")
    group_id = uuid.uuid4().hex
    rows = [
        run_episode(
            task,
            checkout,
            python=python,
            mode=mode,
            policy=policy,
            store=store,
            run_id=run_id,
            group_id=group_id,
            member=member,
            reward_config=reward_config,
        )
        for member in range(members)
    ]
    eligible = [row for row in rows if row["eligible_for_rl"]]
    return {
        "rollouts": rows,
        "groups": grpo_groups(eligible) if len(eligible) >= 2 else [],
        "excluded": len(rows) - len(eligible),
    }


def export_sft(source, destination):
    with sqlite3.connect(
        f"file:{Path(source).resolve() / 'statistics.sqlite'}?mode=ro", uri=True
    ) as db:
        records = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT record_json FROM episodes WHERE status='complete' ORDER BY rowid"
            )
        ]
    accepted = []
    for record in records:
        if (
            record["policy_source"] not in {"teacher_gateway", "learner"}
            or record["split"] != "train"
            or not record["verification"]["passed"]
            or record["policy_error"]
        ):
            continue
        if record["metrics"]["tool_errors"] or record["metrics"]["invalid_actions"]:
            continue
        accepted.append(
            {
                "messages": record["messages"],
                "message_loss_mask": [
                    int(m["role"] == "assistant" and origin == "policy")
                    for m, origin in zip(record["messages"], record["message_sources"], strict=True)
                ],
                "protocol": record["protocol"],
                "rollout_id": record["rollout_id"],
                "policy_source": record["policy_source"],
                "assistant_serialization": "Canonical action JSON for gateway outputs; learner raw text when supplied",
                "tokenization": "Use the selected tokenizer to construct and verify assistant token masks before training",
            }
        )
    destination = Path(destination)
    if destination.exists():
        raise ValueError("Export destination already exists")
    destination.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in accepted))
    return {"accepted": len(accepted), "excluded": len(records) - len(accepted)}
