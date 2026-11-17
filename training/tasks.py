"""Versioned public requests and private cancellation-task specifications."""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from pydantic import Field

from expander.snapshots import file_hash, load_snapshot
from expander.spec import Model

CLOCK = datetime(2024, 5, 15, 15, tzinfo=timezone(timedelta(hours=-5)))


class Task(Model):
    schema_version: Literal["environmentexpander.task/v1"] = "environmentexpander.task/v1"
    task_id: str
    lineage_id: str
    split: Literal["train", "dev", "test"] = "dev"
    domain: Literal["retail", "airline"]
    snapshot: str
    snapshot_manifest_hash: str
    initial_state_hash: str
    request: str
    public_context: dict = Field(default_factory=dict)
    customer_id: str
    records: list[str] = Field(min_length=1)
    reason: str
    seed: int = 0


def can_cancel_airline(record, state):
    if record["status"] is not None:
        return False
    for segment in record["flights"]:
        flight = state["flights"][segment["flight_number"]]
        departure = datetime.fromisoformat(
            segment["date"] + "T" + flight["scheduled_departure_time_est"]
        ).replace(tzinfo=CLOCK.tzinfo)
        if departure <= CLOCK:
            return False
    created = datetime.fromisoformat(record["created_at"])
    if created.tzinfo is None:
        created = created.replace(tzinfo=CLOCK.tzinfo)
    if created > CLOCK:
        return False
    return timedelta(0) <= CLOCK - created <= timedelta(hours=24) or record["cabin"] == "business"


def prepare(snapshot_root, checkout, output, *, per_domain=4, split="dev", domains=None):
    """Freeze a development task set; never read benchmark gold actions."""
    if type(per_domain) is not int or per_domain < 1:
        raise ValueError("per_domain must be a positive integer")
    root = Path(snapshot_root).resolve()
    output = Path(output).resolve()
    tasks = []
    single_snapshot = (root / "manifest.json").is_file()
    if single_snapshot:
        domain = json.loads((root / "manifest.json").read_text())["domain"]
        if domains is not None and set(domains) != {domain}:
            raise ValueError("Selected domains do not match the single snapshot")
        domains = [domain]
    else:
        domains = domains or ("retail", "airline")
    if len(set(domains)) != len(domains) or any(d not in {"retail", "airline"} for d in domains):
        raise ValueError("Choose distinct retail and/or airline domains")
    for domain in domains:
        domain_root = root if single_snapshot else root / domain
        snapshot = load_snapshot(domain_root, checkout)
        source = json.loads((Path(checkout) / "data/tau2/domains" / domain / "db.json").read_text())
        new_users = set(snapshot.state["users"]) - set(source["users"])
        accepted = 0
        for uid in sorted(new_users):
            user = snapshot.state["users"][uid]
            linked = "orders" if domain == "retail" else "reservations"
            keys = [
                key
                for key in user[linked]
                if (
                    snapshot.state[linked][key]["status"] == "pending"
                    if domain == "retail"
                    else can_cancel_airline(snapshot.state[linked][key], snapshot.state)
                )
            ]
            if not keys:
                continue
            reason = "ordered by mistake" if domain == "retail" else "change of plan"
            if domain == "retail":
                request = (
                    f"My email is {user['email']}. Please cancel all my pending orders because I ordered them by mistake. "
                    "Tell me which orders you cancelled and the total refund."
                )
            else:
                keys = keys[:1]
                request = (
                    f"My user ID is {uid}. Please cancel reservation {keys[0]} because of a change of plan. "
                    "Tell me the reservation ID and the total refund."
                )
            lineage = f"tau2/{snapshot.revision}/{domain}/cancel/{uid}"
            task_id = hashlib.sha256((lineage + snapshot.manifest_hash).encode()).hexdigest()[:20]
            tasks.append(
                Task(
                    task_id=task_id,
                    lineage_id=lineage,
                    split=split,
                    domain=domain,
                    snapshot=str(domain_root),
                    snapshot_manifest_hash=snapshot.manifest_hash,
                    initial_state_hash=snapshot.runtime_hash,
                    request=request,
                    public_context={"email": user["email"]}
                    if domain == "retail"
                    else {"user_id": uid, "record_ids": keys},
                    customer_id=uid,
                    records=keys,
                    reason=reason,
                    seed=accepted,
                )
            )
            accepted += 1
            if accepted >= per_domain:
                break
        if accepted == 0:
            raise ValueError(f"No eligible generated {domain} cancellation tasks")
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError("Task manifest already exists")
    output.write_text("".join(t.model_dump_json() + "\n" for t in tasks))
    return tasks


def load_tasks(path):
    tasks = [
        Task.model_validate_json(line)
        for line in Path(path).read_text().splitlines()
        if line.strip()
    ]
    seen = set()
    lineages = {}
    snapshots = {}
    for task in tasks:
        if task.task_id in seen:
            raise ValueError("Duplicate task ID")
        seen.add(task.task_id)
        for value, registry in ((task.lineage_id, lineages), (task.initial_state_hash, snapshots)):
            if value in registry and registry[value] != task.split:
                raise ValueError("Cross-split task lineage or snapshot leakage")
            registry[value] = task.split
        if file_hash(Path(task.snapshot) / "manifest.json") != task.snapshot_manifest_hash:
            raise ValueError("Task snapshot changed after manifest publication")
    return tasks
