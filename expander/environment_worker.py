"""Credential-free child process for trusted pinned tau2 tools.

Only JSON tool arguments are accepted. This is process isolation, not a general
filesystem or network sandbox for arbitrary Python.
"""

import argparse
import json
import random
import resource
import sys
from pathlib import Path

from pydantic import BaseModel, ValidationError

from .tau_expansion import components, digest

MAX_FRAME = 24_000_000


def json_value(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return value


def bounded_observation(value, budget):
    wire = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    if len(wire) <= budget:
        return value
    low, high, best = 0, min(len(wire), budget), None
    while low <= high:
        middle = (low + high) // 2
        candidate = {
            "truncated": True,
            "total_bytes": len(wire),
            "preview": wire[:middle].decode("utf-8", errors="ignore"),
        }
        if len(json.dumps(candidate, ensure_ascii=False).encode()) <= budget:
            best, low = candidate, middle + 1
        else:
            high = middle - 1
    if best is None:
        raise ValueError("Observation budget is too small")
    return best


class Worker:
    def __init__(self, checkout, domain, revision, observation_bytes):
        # No toolkit or database exists until an explicit reset frame arrives.
        self.checkout, self.domain, self.revision = checkout, domain, revision
        self.observation_bytes = observation_bytes
        self.model = self.factory = self.toolkit = self.tools = None

    def handle(self, message):
        operation = message.get("operation")
        if operation == "reset":
            from .snapshots import verify_checkout

            verify_checkout(self.checkout, self.revision)
            if self.model is None:
                self.model, self.factory = components(self.domain, Path(self.checkout).resolve())
            random.seed(message["seed"])
            state = self.model.model_validate(message["state"])
            if digest(state.model_dump(mode="json")) != message["state_hash"]:
                raise ValueError("Runtime model normalization changed the frozen state")
            self.toolkit = self.factory(state)
            self.tools = self.toolkit.get_tools()
            schemas = [tool.openai_schema for tool in self.tools.values()]
            if digest(schemas) != message["tools_hash"]:
                raise ValueError("Runtime tools differ from the frozen schemas")
            return {
                "state_hash": digest(self.state()),
                "tools": schemas,
                "python_version": sys.version.split()[0],
            }
        if self.toolkit is None:
            raise ValueError("Reset the environment before use")
        if operation == "state":
            return {"state": self.state(), "state_hash": digest(self.state())}
        if operation != "call":
            raise ValueError("Unsupported worker operation")
        name, arguments = message["tool"], message["arguments"]
        before = digest(self.state())
        invoked = False
        try:
            if name not in self.tools:
                raise ValueError("Unknown tool")
            tool = self.tools[name]
            fields = set(tool.params.model_fields)
            if set(arguments) - fields:
                raise ValueError("Unknown tool argument")
            # JSON validation supports enum/date values without accepting stringified numbers.
            params = tool.params.model_validate_json(
                json.dumps(arguments, allow_nan=False), strict=True
            )
            invoked = True
            observation = json_value(tool(**params.model_dump(mode="json")))
            error = False
        except ValidationError as exc:
            observation = {
                "error": "Invalid tool arguments",
                "details": exc.errors(
                    include_url=False, include_context=False, include_input=False
                ),
            }
            error = True
        except (ValueError, KeyError, TypeError, ArithmeticError, MemoryError) as exc:
            observation, error = {"error": str(exc)[:2000]}, True
        return {
            "observation": bounded_observation(observation, self.observation_bytes),
            "error": error,
            "invoked": invoked,
            "before": before,
            "after": digest(self.state()),
        }

    def state(self):
        return self.toolkit.db.model_dump(mode="json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True)
    parser.add_argument("--domain", choices=["retail", "airline"], required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--observation-bytes", type=int, default=32000)
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    worker = Worker(args.checkout, args.domain, args.revision, args.observation_bytes)
    while True:
        raw = sys.stdin.buffer.readline(MAX_FRAME + 1)
        if not raw:
            return
        if len(raw) > MAX_FRAME or not raw.endswith(b"\n"):
            return
        request = {}
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise TypeError("Expected a request object")
            response = {"ok": True, **worker.handle(request)}
        except (ValueError, TypeError, KeyError, OSError, ImportError, RuntimeError) as exc:
            response = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:2000]}"}
        response["request_id"] = request.get("_id") if isinstance(request, dict) else None
        payload = json.dumps(response, ensure_ascii=False, allow_nan=False).encode() + b"\n"
        if len(payload) > MAX_FRAME:
            payload = b'{"ok":false,"error":"Worker response exceeds frame limit"}\n'
        sys.stdout.buffer.write(payload)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
