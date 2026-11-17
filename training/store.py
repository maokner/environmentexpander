"""Durable SQLite rollout statistics with JSONL and episode artifact exports."""

import json
import math
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


class RolloutStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=False, mode=0o700)
        (self.root / "episodes").mkdir(mode=0o700)
        path = self.root / "statistics.sqlite"
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE runs(run_id TEXT PRIMARY KEY,created_at TEXT NOT NULL,configuration TEXT NOT NULL);
            CREATE TABLE episodes(rollout_id TEXT PRIMARY KEY,run_id TEXT NOT NULL,task_id TEXT NOT NULL,
              group_id TEXT NOT NULL,member INTEGER NOT NULL,split TEXT NOT NULL,domain TEXT NOT NULL,
              mode TEXT NOT NULL,policy_id TEXT NOT NULL,policy_source TEXT NOT NULL,
              status TEXT NOT NULL,reward REAL,record_json TEXT,
              FOREIGN KEY(run_id) REFERENCES runs(run_id));
            CREATE TABLE steps(rollout_id TEXT NOT NULL,step INTEGER NOT NULL,
              record_json TEXT NOT NULL,PRIMARY KEY(rollout_id,step),
              FOREIGN KEY(rollout_id) REFERENCES episodes(rollout_id));
            CREATE INDEX episodes_by_task ON episodes(task_id,mode,policy_id);
            CREATE INDEX episodes_by_group ON episodes(group_id);
            CREATE VIEW episode_statistics AS
              SELECT rollout_id,run_id,task_id,group_id,member,split,domain,mode,policy_id,policy_source,reward,
                json_extract(record_json,'$.verification.passed') AS success,
                json_extract(record_json,'$.metrics.termination') AS termination,
                json_extract(record_json,'$.metrics.policy_violations') AS policy_violations,
                json_extract(record_json,'$.metrics.tool_errors') AS tool_errors,
                json_extract(record_json,'$.metrics.invalid_actions') AS invalid_actions,
                json_extract(record_json,'$.metrics.tool_attempts') AS tool_attempts,
                json_extract(record_json,'$.metrics.prompt_tokens') AS prompt_tokens,
                json_extract(record_json,'$.metrics.completion_tokens') AS completion_tokens,
                json_extract(record_json,'$.metrics.wall_seconds') AS wall_seconds,
                json_extract(record_json,'$.metrics.policy_seconds') AS policy_seconds,
                json_extract(record_json,'$.metrics.tool_seconds') AS tool_seconds,
                json_extract(record_json,'$.eligible_for_rl') AS eligible_for_rl,
                json_extract(record_json,'$.policy_error') AS policy_error
              FROM episodes WHERE status='complete';
        """)

    def start_run(self, run_id, configuration):
        with self.db:
            self.db.execute(
                "INSERT INTO runs VALUES(?,?,?)",
                (run_id, datetime.now(UTC).isoformat(), encode(configuration)),
            )

    def start_episode(
        self, rollout_id, run_id, task, group_id, member, mode, policy_id, policy_source
    ):
        with self.db:
            self.db.execute(
                "INSERT INTO episodes VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                (
                    rollout_id,
                    run_id,
                    task.task_id,
                    group_id,
                    member,
                    task.split,
                    task.domain,
                    mode,
                    policy_id,
                    policy_source,
                    "running",
                ),
            )

    def step(self, rollout_id, index, record):
        payload = encode(record)
        with self.db:
            self.db.execute("INSERT INTO steps VALUES(?,?,?)", (rollout_id, index, payload))
        with (self.root / "steps.jsonl").open("a") as stream:
            stream.write(encode({"rollout_id": rollout_id, "step": index, **record}) + "\n")

    def finish(self, rollout_id, record):
        payload = encode(record)
        with self.db:
            cursor = self.db.execute(
                "UPDATE episodes SET status='complete',reward=?,record_json=? WHERE rollout_id=? AND status='running'",
                (record["reward"], payload, rollout_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Episode must exist and be running before completion")
        temporary = self.root / "episodes" / f"{rollout_id}.json.writing"
        temporary.write_text(payload + "\n")
        temporary.replace(temporary.with_suffix(""))
        with (self.root / "rollouts.jsonl").open("a") as stream:
            stream.write(payload + "\n")

    def summary(self):
        groups = {}
        query = """
            SELECT domain,mode,policy_source,count(*),sum(success),avg(reward),
              avg(reward*reward),count(reward),sum(policy_violations),sum(tool_errors),
              sum(completion_tokens),count(completion_tokens),avg(wall_seconds),
              avg(tool_attempts),sum(policy_error IS NOT NULL),sum(success AND reward IS NOT NULL)
            FROM episode_statistics GROUP BY domain,mode,policy_source
        """
        completed = 0
        for row in self.db.execute(query):
            (
                domain,
                mode,
                source,
                count,
                successes,
                mean,
                mean_square,
                evaluated,
                violations,
                errors,
                tokens,
                known_tokens,
                wall,
                calls,
                backend_errors,
                evaluated_successes,
            ) = row
            completed += count
            groups[f"{domain}/{mode}/{source}"] = {
                "episodes": count,
                "successes": successes,
                "success_rate": successes / count,
                "evaluated_episodes": evaluated,
                "evaluated_success_rate": evaluated_successes / evaluated if evaluated else None,
                "mean_reward": mean,
                "reward_std": math.sqrt(max(0.0, mean_square - mean * mean)) if evaluated else None,
                "policy_violations": violations,
                "tool_errors": errors,
                "completion_tokens": tokens if known_tokens == count else None,
                "token_usage_complete": known_tokens == count,
                "mean_wall_seconds": wall,
                "mean_tool_attempts": calls,
                "policy_backend_errors": backend_errors,
            }
        result = {
            "groups": groups,
            "completed": completed,
            "unfinished": self.db.execute(
                "SELECT count(*) FROM episodes WHERE status!='complete'"
            ).fetchone()[0],
        }
        (self.root / "summary.json").write_text(encode(result) + "\n")
        return result

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
