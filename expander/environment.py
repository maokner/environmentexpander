"""Resettable process-isolated tau2 tool episodes over frozen candidate snapshots."""

import argparse
import copy
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .environment_worker import MAX_FRAME
from .ptc.program import execute
from .snapshots import file_hash, load_snapshot
from .spec import Model
from .tau_expansion import digest


class Limits(Model):
    turns: int = Field(default=64, ge=1, le=4096)
    tool_calls: int = Field(default=64, ge=1, le=4096)
    action_bytes: int = Field(default=16000, ge=512, le=100000)
    observation_bytes: int = Field(default=32000, ge=512, le=1000000)
    transcript_bytes: int = Field(default=256000, ge=4096, le=32000000)
    tool_timeout: float = Field(default=10, gt=0, le=300)
    startup_timeout: float = Field(default=30, gt=0, le=300)
    wall_seconds: float = Field(default=300, gt=0, le=3600)


class Action(Model):
    kind: Literal["tool", "program", "finish"]
    tool: str | None = None
    arguments: dict = Field(default_factory=dict)
    code: str | None = None
    answer: str = ""

    @model_validator(mode="after")
    def shape(self):
        if self.kind == "tool" and (not self.tool or self.code is not None or self.answer):
            raise ValueError("Tool actions require a name and arguments only")
        if self.kind == "program" and (
            not self.code or self.tool is not None or self.arguments or self.answer
        ):
            raise ValueError("Program actions require code only")
        if self.kind == "finish" and (
            self.tool is not None or self.arguments or self.code is not None
        ):
            raise ValueError("Finish actions accept an answer only")
        return self


class WorkerError(RuntimeError):
    pass


class _ProgramTools:
    def __init__(self, callback):
        self._callback = callback

    def call(self, name, arguments):
        return self._callback(name, arguments)


class Tau2Environment:
    """Trusted local tool harness, without a user simulator or benchmark scorer.

    A separate process owns state and executes pinned tools. Policy programs use
    the bounded interpreter and at most one tool call per turn, matching the
    upstream one-tool-per-turn policies. No arbitrary Python is executed.
    """

    def __init__(
        self, bundle, checkout, *, python=None, mode="direct", limits=None, tool_guard=None
    ):
        if mode not in {"direct", "ptc"}:
            raise ValueError("Mode must be direct or ptc")
        self._tool_guard = tool_guard
        self._snapshot = load_snapshot(bundle, checkout)
        self._adapter_hashes = {
            name: file_hash(Path(__file__).parent / name)
            for name in (
                "environment.py",
                "environment_worker.py",
                "snapshots.py",
                "ptc/program.py",
            )
        }
        self._worker_python = None
        self._checkout = Path(checkout).resolve()
        self._python = str(Path(python or sys.executable).absolute())
        self.mode = mode
        self.limits = Limits.model_validate(limits or {})
        self._process = None
        self._request_id = 0
        self._done = True
        self._termination = "not_started"
        self._trace = []
        self._events = []
        self._answer = None
        self._seed = None
        self._calls = self._turns = self._executed = self._transcript_bytes = 0
        self._state_hash = self._snapshot.runtime_hash
        self._state_known = True
        self._started = None

    def _worker_command(self):
        return [
            self._python,
            "-I",
            "-u",
            "-m",
            "expander.environment_worker",
            "--checkout",
            str(self._checkout),
            "--domain",
            self._snapshot.domain,
            "--revision",
            self._snapshot.revision,
            "--observation-bytes",
            str(self.limits.observation_bytes),
        ]

    def _start(self):
        # Credentials, HOME, model endpoints, proxy settings and service tokens
        # are deliberately absent. The tool worker needs only local source/data.
        env = {
            "PATH": os.defpath,
            "LANG": "C.UTF-8",
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "CUDA_VISIBLE_DEVICES": "",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        }
        self._process = subprocess.Popen(
            self._worker_command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            start_new_session=True,
        )
        os.set_blocking(self._process.stdin.fileno(), False)
        os.set_blocking(self._process.stdout.fileno(), False)

    def _rpc(self, message, timeout):
        process = self._process
        if process is None or process.poll() is not None:
            raise WorkerError("Environment worker is not running")
        self._request_id += 1
        request_id = self._request_id
        payload = (
            json.dumps({"_id": request_id, **message}, ensure_ascii=False, allow_nan=False).encode()
            + b"\n"
        )
        if len(payload) > MAX_FRAME:
            raise WorkerError("Environment request exceeds frame limit")
        deadline, offset, received = time.monotonic() + timeout, 0, bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Environment operation timed out")
                for key, _ in selector.select(remaining):
                    if key.fileobj is process.stdin:
                        try:
                            offset += os.write(
                                process.stdin.fileno(), payload[offset : offset + 65536]
                            )
                        except BlockingIOError:
                            continue
                        except BrokenPipeError as exc:
                            raise WorkerError("Environment worker closed its input") from exc
                        if offset == len(payload):
                            selector.unregister(process.stdin)
                    else:
                        try:
                            chunk = os.read(process.stdout.fileno(), 65536)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            raise WorkerError("Environment worker exited without a response")
                        received.extend(chunk)
                        if len(received) > MAX_FRAME:
                            raise WorkerError("Environment response exceeds frame limit")
                        if b"\n" not in received:
                            continue
                        line, _, extra = received.partition(b"\n")
                        if extra.strip() or offset != len(payload):
                            raise WorkerError("Invalid environment framing")
                        try:
                            response = json.loads(line)
                        except (ValueError, UnicodeError) as exc:
                            raise WorkerError("Invalid environment JSON response") from exc
                        if (
                            not isinstance(response, dict)
                            or response.get("request_id") != request_id
                        ):
                            raise WorkerError("Environment response ID mismatch")
                        if response.get("ok") is not True:
                            raise WorkerError(
                                str(response.get("error", "Environment worker failed"))[:2000]
                            )
                        return response

    def _stop(self):
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=2)
        for stream in (process.stdin, process.stdout):
            stream.close()

    def reset(self, request="", *, seed=0):
        if (
            not isinstance(request, str)
            or len(request.encode()) > self.limits.action_bytes
            or type(seed) is not int
        ):
            raise ValueError("Reset requires a bounded public request and integer seed")
        self._stop()
        self._start()
        try:
            response = self._rpc(
                {
                    "operation": "reset",
                    "state": self._snapshot.state,
                    "state_hash": self._snapshot.runtime_hash,
                    "tools_hash": digest(self._snapshot.tools),
                    "seed": seed,
                },
                self.limits.startup_timeout,
            )
            if response["state_hash"] != self._snapshot.runtime_hash or digest(
                response["tools"]
            ) != digest(self._snapshot.tools):
                raise WorkerError("Worker initial state or schemas differ from the snapshot")
            policy = self._snapshot.policy
            if self.mode == "ptc":
                policy += "\nPTC interface: use the bounded Python subset; each program may call at most one upstream tool. Assign a result dictionary. No imports or arbitrary Python.\n"
            visible = {
                "request": request,
                "policy": policy,
                "tools": copy.deepcopy(response["tools"]),
                "interface": self.mode,
                "action_schema": Action.model_json_schema(),
                "limits": self.limits.model_dump(),
            }
            size = len(json.dumps(visible, ensure_ascii=False).encode())
            if size > self.limits.transcript_bytes:
                raise ValueError("Public initialization exceeds transcript budget")
        except (WorkerError, TimeoutError, ValueError, KeyError):
            self._stop()
            raise
        self._calls = self._turns = self._executed = 0
        self._trace, self._transcript_bytes = [], size
        self._events, self._answer, self._seed = [], None, seed
        self._state_hash, self._state_known = response["state_hash"], True
        self._worker_python = response.get("python_version")
        self._done, self._termination = False, None
        self._started = time.monotonic()
        return visible

    def _call(self, name, arguments):
        if self._calls >= self.limits.tool_calls:
            raise ValueError("Episode tool-call limit")
        self._calls += 1
        before = self._state_hash
        record = {
            "tool": name,
            "arguments": copy.deepcopy(arguments),
            "before": before,
            "after": None,
            "error": True,
            "invoked": False,
        }
        self._trace.append(record)
        if self._tool_guard is not None:
            try:
                self._tool_guard(name, arguments)
            except ValueError as exc:
                record.update(after=before, blocked=True, duration_seconds=0.0, observation_bytes=0)
                return {"error": str(exc)[:2000], "policy_blocked": True}
        started = time.monotonic()
        remaining = self.limits.wall_seconds - (time.monotonic() - self._started)
        try:
            response = self._rpc(
                {"operation": "call", "tool": name, "arguments": arguments},
                min(self.limits.tool_timeout, max(0.001, remaining)),
            )
        except (WorkerError, TimeoutError):
            record["duration_seconds"] = time.monotonic() - started
            self._state_known = False
            raise
        if (
            response.get("before") != before
            or type(response.get("error")) is not bool
            or type(response.get("invoked")) is not bool
        ):
            self._state_known = False
            raise WorkerError("Worker returned inconsistent tool-call metadata")
        observation = response["observation"]
        if (
            len(json.dumps(observation, ensure_ascii=False).encode())
            > self.limits.observation_bytes
        ):
            self._state_known = False
            raise WorkerError("Worker exceeded observation budget")
        self._state_hash = response["after"]
        record.update(
            after=response["after"],
            error=response["error"],
            invoked=response["invoked"],
            duration_seconds=time.monotonic() - started,
            observation_bytes=len(json.dumps(observation, ensure_ascii=False).encode()),
            observation_truncated=isinstance(observation, dict)
            and observation.get("truncated") is True,
            blocked=False,
        )
        self._executed += response["invoked"]
        return observation

    def step(self, action):
        if self._done:
            raise RuntimeError("Episode terminated; reset before stepping")
        self._turns += 1
        termination = None
        action_error = False
        logged_action = {"invalid": True}
        wire_bytes = self.limits.action_bytes
        try:
            wire = json.dumps(action, ensure_ascii=False, allow_nan=False)
            wire_bytes = len(wire.encode())
            if wire_bytes > self.limits.action_bytes:
                raise ValueError("Action exceeds byte budget")
            logged_action = json.loads(wire)
            decision = Action.model_validate_json(wire)
            if time.monotonic() - self._started >= self.limits.wall_seconds:
                termination = "wall_limit"
                raise TimeoutError("Episode wall-time limit")
            if decision.kind == "finish":
                self._answer = decision.answer
                observation = {"finished": True}
                termination = "finish"
            elif decision.kind == "tool":
                if self.mode != "direct":
                    raise ValueError("Direct tool actions are unavailable in ptc mode")
                observation = self._call(decision.tool, decision.arguments)
            else:
                if self.mode != "ptc":
                    raise ValueError("Programs are unavailable in direct mode")
                observation = execute(
                    decision.code, _ProgramTools(self._call), extended=True, max_calls=1
                )
        except TimeoutError:
            action_error = True
            observation, termination = (
                {"error": "Environment operation timed out"},
                termination or "worker_timeout",
            )
            self._stop()
        except WorkerError as exc:
            action_error = True
            observation, termination = {"error": str(exc)}, "worker_error"
            self._state_known = False
            self._stop()
        except (
            ValueError,
            TypeError,
            KeyError,
            SyntaxError,
            RecursionError,
            ArithmeticError,
        ) as exc:
            action_error = True
            observation = {"error": str(exc)[:2000]}
        # Program-local results are bounded too, independently of tool responses.
        from .environment_worker import bounded_observation

        observation = bounded_observation(observation, self.limits.observation_bytes)
        self._transcript_bytes += len(json.dumps(observation, ensure_ascii=False).encode()) + min(
            wire_bytes, self.limits.action_bytes
        )
        if termination is None and self._transcript_bytes > self.limits.transcript_bytes:
            termination, observation = "transcript_limit", {"error": "Episode transcript limit"}
        if termination is None and self._calls >= self.limits.tool_calls:
            termination = "tool_limit"
        if termination is None and self._turns >= self.limits.turns:
            termination = "turn_limit"
        if termination is not None:
            self._done, self._termination = True, termination
        self._events.append(
            {
                "action": logged_action,
                "observation": copy.deepcopy(observation),
                "terminated": self._done,
                "error": action_error,
            }
        )
        return {"observation": observation, "terminated": self._done}

    def export_state(self):
        if not self._state_known:
            raise RuntimeError("Final state is unknown after worker failure; reset required")
        if self._process is None:
            raise RuntimeError("Environment worker is closed; reset required")
        try:
            response = self._rpc({"operation": "state"}, self.limits.tool_timeout)
            if (
                digest(response["state"]) != response["state_hash"]
                or response["state_hash"] != self._state_hash
            ):
                raise WorkerError("Exported state hash mismatch")
        except (WorkerError, TimeoutError, KeyError):
            self._done, self._termination, self._state_known = True, "worker_error", False
            self._stop()
            raise
        return response["state"]

    def trace_since(self, index=0):
        """Trusted host diagnostics, not a registered policy tool."""
        if type(index) is not int or index < 0:
            raise ValueError("Trace index must be nonnegative")
        return copy.deepcopy(self._trace[index:])

    def statistics(self):
        """Return counters without copying the growing observation transcript."""
        return {
            "environment": f"tau2-{self._snapshot.domain}-tools-v1",
            "adapter_source_hashes": self._adapter_hashes.copy(),
            "worker_python": self._worker_python,
            "tool_revision": self._snapshot.revision,
            "mode": self.mode,
            "seed": self._seed,
            "termination": self._termination,
            "policy_turns": self._turns,
            "tool_attempts": self._calls,
            "executed_tool_calls": self._executed,
            "tool_errors": sum(
                row["error"] and not row.get("blocked", False) for row in self._trace
            ),
            "policy_blocks": sum(row.get("blocked", False) for row in self._trace),
            "action_errors": sum(event["error"] for event in self._events),
            "truncated_tool_observations": sum(
                row.get("observation_truncated", False) for row in self._trace
            ),
            "truncated_observations": sum(
                isinstance(event["observation"], dict)
                and event["observation"].get("truncated") is True
                for event in self._events
            ),
            "tool_seconds": sum(row.get("duration_seconds", 0) for row in self._trace),
            "transcript_bytes": self._transcript_bytes,
            "initial_state_hash": self._snapshot.runtime_hash,
            "final_state_hash": self._state_hash if self._state_known else None,
            "snapshot_manifest_hash": self._snapshot.manifest_hash,
        }

    def result(self):
        if self._started is None or not self._done:
            raise RuntimeError("Episode has not terminated")
        return {
            **self.statistics(),
            "answer": self._answer,
            "events": copy.deepcopy(self._events),
            "trace": copy.deepcopy(self._trace),
            "reward": None,
            "evaluation": "not_configured",
        }

    def close(self):
        self._stop()
        if not self._done:
            self._done, self._termination = True, "closed"

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    publish_parser = commands.add_parser(
        "publish", help="Freeze validated generated data for execution"
    )
    publish_parser.add_argument("source", type=Path)
    publish_parser.add_argument("destination", type=Path)
    publish_parser.add_argument("--checkout", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "publish":
        from .snapshots import publish

        print(json.dumps(publish(args.source, args.destination, args.checkout), indent=2))


if __name__ == "__main__":
    main()
