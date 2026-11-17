"""Deterministically export registered tau2 tools as ordinary Python methods.

The original Python business logic stays in the pinned worker. The generated
module provides signatures and callable bindings, rather than synthesizing tools.
"""

import argparse
import ast
import hashlib
import json
import keyword
import shutil
import zipfile
from pathlib import Path

from .code_metrics import code_statistics
from .snapshots import FILES, file_hash, load_snapshot

RESERVED = {
    "self",
    "_invoke",
    "reset",
    "close",
    "state",
    "statistics",
    "__init__",
    "__enter__",
    "__exit__",
}


def identifier(value, *, method=False):
    if (
        not isinstance(value, str)
        or not value.isidentifier()
        or keyword.iskeyword(value)
        or value.startswith("_")
        or value == "self"
        or (method and value in RESERVED)
    ):
        raise ValueError("Unsupported or reserved Python identifier")
    return value


def annotation(schema):
    if "anyOf" in schema:
        return " | ".join(dict.fromkeys(annotation(s) for s in schema["anyOf"]))
    if schema.get("enum"):
        return "Literal[" + ", ".join(repr(v) for v in schema["enum"]) + "]"
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(annotation({"type": t}) for t in kind)
    if kind == "array":
        return "list[" + annotation(schema.get("items", {})) + "]"
    return {
        "string": "str",
        "number": "float",
        "integer": "int",
        "boolean": "bool",
        "null": "None",
        "object": "dict[str, Any]",
    }.get(kind, "Any")


HEADER = '''"""Generated automatically from registered tau2 schemas. No model calls.

All tool calls use the pinned original implementation on private expanded state.
Tool failures return structured error observations, as in Tau2Environment.
"""
import hashlib
import json
from pathlib import Path
from typing import Any{literal_import}

from expander.environment import Tau2Environment

_UNSET = object()
SCHEMA_SHA256 = {schema_hash!r}

class ToolFunctions:
    def __init__(self, checkout, *, python=None, snapshot=None, limits=None):
        self._env = Tau2Environment(snapshot or Path(__file__).parent / "snapshot", checkout,
                                    python=python, mode="direct", limits=limits)
        actual = hashlib.sha256(json.dumps(self._env._snapshot.tools, sort_keys=True).encode()).hexdigest()
        if actual != SCHEMA_SHA256:
            raise ValueError("Tool schemas differ from this generated adapter")

    def reset(self, *, seed=0):
        return self._env.reset(seed=seed)

    def _invoke(self, name, arguments):
        arguments = {{k: v for k, v in arguments.items() if v is not _UNSET}}
        return self._env.step({{"kind":"tool", "tool":name, "arguments":arguments}})["observation"]

    def state(self):
        return self._env.export_state()

    def statistics(self):
        return self._env.statistics()

    def close(self):
        self._env.close()

    def __enter__(self):
        self.reset()
        return self

    def __exit__(self, *args):
        self.close()

'''


def render(schemas):
    schema_hash = hashlib.sha256(json.dumps(schemas, sort_keys=True).encode()).hexdigest()
    needs_literal = any(
        "Literal[" in annotation(prop)
        for tool in schemas
        for prop in tool["function"]["parameters"].get("properties", {}).values()
    )
    source = HEADER.format(
        schema_hash=schema_hash, literal_import=", Literal" if needs_literal else ""
    )
    names = []
    for entry in schemas:
        function = entry["function"]
        name = identifier(function["name"], method=True)
        if name in names:
            raise ValueError("Duplicate registered tool")
        names.append(name)
        params = function["parameters"]
        properties = params.get("properties", {})
        required = set(params.get("required", []))
        if not required <= set(properties):
            raise ValueError("Required field absent from schema")
        parameters = []
        for field, schema in properties.items():
            identifier(field)
            parameters.append(
                field + ": " + annotation(schema) + ("" if field in required else " = _UNSET")
            )
        suffix = ", *, " + ", ".join(parameters) if parameters else ""
        arguments = "{" + ", ".join(repr(field) + ": " + field for field in properties) + "}"
        source += f"    def {name}(self{suffix}) -> Any:\n"
        source += (
            "        "
            + repr(function.get("description", "Call the registered " + name + " tool."))
            + "\n"
        )
        source += f"        return self._invoke({name!r}, {arguments})\n\n"
    ast.parse(source)
    return source


def export(snapshot, checkout, output):
    snapshot = load_snapshot(snapshot, checkout)
    output = Path(output).resolve()
    source = render(snapshot.tools)
    output.mkdir(parents=True, exist_ok=False)
    bundle = output / "retail_python" if snapshot.domain == "retail" else output / "airline_python"
    bundle.mkdir()
    (bundle / "tools.py").write_text(source)
    (bundle / "__init__.py").write_text(
        'from .tools import ToolFunctions\n\n__all__ = ["ToolFunctions"]\n'
    )
    (bundle / "snapshot").mkdir()
    for name in (*FILES, "manifest.json"):
        shutil.copyfile(snapshot.root / name, bundle / "snapshot" / name)
    original = Path(checkout) / f"src/tau2/domains/{snapshot.domain}/tools.py"
    (bundle / "upstream_tools.py.txt").write_bytes(original.read_bytes())
    methods = []
    tree = ast.parse(source)
    for node in next(n for n in tree.body if isinstance(n, ast.ClassDef)).body:
        if isinstance(node, ast.FunctionDef) and node.name in {
            s["function"]["name"] for s in snapshot.tools
        }:
            lines = source.splitlines(keepends=True)
            text = "".join(lines[node.lineno - 1 : node.end_lineno])
            methods.append({"name": node.name, "source": text, **code_statistics(text)})
    manifest = {
        "schema_version": "environmentexpander.python-tools/v1",
        "domain": snapshot.domain,
        "source_revision": snapshot.revision,
        "source_tool_file_hash": file_hash(original),
        "snapshot_manifest_hash": snapshot.manifest_hash,
        "tool_count": len(methods),
        "method": "Enumerate registered schemas; emit Python signatures; bind to pinned original Python implementations.",
        "model_calls": 0,
        "model_tokens": 0,
        "module_statistics": code_statistics(source),
        "upstream_source_statistics": code_statistics(original.read_text()),
        "methods": methods,
        "files": {
            str(p.relative_to(bundle)): file_hash(p)
            for p in sorted(bundle.rglob("*"))
            if p.is_file()
        },
    }
    (bundle / "README.md").write_text(f"""# Expanded tau2 {snapshot.domain} Python tools

This bundle contains the expanded database, all {len(methods)} registered tools as Python methods, their schemas and source policy, the source tool implementation for inspection, and hashes.
The adapters are generated from schemas without any LLM calls.
The original business logic already exists in tau2 as Python; it runs unchanged in a private worker.
These wrappers return JSON-compatible observations and structured errors rather than native Pydantic objects or upstream exceptions.

Install this project's `environmentexpander` package in the calling interpreter.
Install the tau2 checkout at `{snapshot.revision}` and its dependencies in a separate worker environment.
Pass that checkout and its virtual environment Python explicitly.
Keep this directory beside the example script so it is importable.

```python
from {bundle.name} import ToolFunctions

with ToolFunctions("/path/to/tau2-checkout", python="/path/to/tau2-venv/bin/python") as tools:
    print(tools.list_all_product_types())
    print(tools.calculate(expression="2 + 3"))
```

Every instance/reset gets fresh database state.
Mutations affect that instance only and never rewrite the frozen snapshot files.
The tool layer does not enforce conversational confirmation by itself; use TrainingEpisode for task/policy guards and rewards.
No arbitrary Python is executed in the worker; only registered JSON tool calls are accepted.
The tools are Python callables on the trusted host, not standalone reimplementations with no dependencies.
The bundled snapshot contains the original benchmark records plus generated additions.
""")
    manifest["files"] = {
        str(p.relative_to(bundle)): file_hash(p) for p in sorted(bundle.rglob("*")) if p.is_file()
    }
    (bundle / "adapter-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    archive = output / f"{bundle.name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(bundle.rglob("*")):
            if p.is_file():
                z.write(p, str(p.relative_to(output)))
    return {"bundle": str(bundle), "archive": str(archive), "manifest": manifest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = export(args.snapshot, args.checkout, args.output)
    print(
        json.dumps(
            {
                "tool_count": result["manifest"]["tool_count"],
                "archive": result["archive"],
                "module_statistics": result["manifest"]["module_statistics"],
                "model_calls": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
