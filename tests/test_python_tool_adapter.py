"""Deterministic signatures, safe code emission, and exact source accounting."""

import importlib.util
import inspect
import json
import types
import zipfile

import pytest

from expander.code_metrics import code_statistics
from expander.snapshots import FILES, Snapshot
from expander.tool_adapter import export, render
from training.telemetry import rollout_statistics

SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "set_address",
            "description": 'A description with quotes: """ and newlines\nNo code is executed.',
            "parameters": {
                "type": "object",
                "properties": {
                    "state": {"type": "string"},
                    "city": {"type": "string", "default": "Boston"},
                },
                "required": ["state"],
            },
        },
    }
]


def test_generated_methods_preserve_names_bind_arguments_and_omit_missing_values(
    monkeypatch, tmp_path
):
    class FakeEnvironment:
        def __init__(self, *args, **kwargs):
            self._snapshot = types.SimpleNamespace(tools=SCHEMAS)
            self.calls = []

        def step(self, action):
            self.calls.append(action)
            return {"observation": action["arguments"]}

    monkeypatch.setattr("expander.environment.Tau2Environment", FakeEnvironment)
    source = render(SCHEMAS)
    assert source == render(SCHEMAS)
    path = tmp_path / "tools.py"
    path.write_text(source)
    spec = importlib.util.spec_from_file_location("adapter_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    adapter = module.ToolFunctions("checkout")
    assert adapter.set_address(state="MA") == {"state": "MA"}
    assert adapter.set_address(state="CA", city="San Jose") == {"state": "CA", "city": "San Jose"}
    assert list(inspect.signature(adapter.set_address).parameters) == ["state", "city"]
    with pytest.raises(TypeError):
        adapter.set_address(unknown="field")


@pytest.mark.parametrize("name", ["close", "self", "class", "bad-name", "x);print(1)"])
def test_codegen_rejects_unsafe_or_conflicting_tool_names(name):
    schemas = json.loads(json.dumps(SCHEMAS))
    schemas[0]["function"]["name"] = name
    with pytest.raises(ValueError):
        render(schemas)


def test_export_allowlists_snapshot_files_and_hashes_readme(tmp_path, monkeypatch):
    root = tmp_path / "snapshot"
    root.mkdir()
    for name in (*FILES, "manifest.json"):
        (root / name).write_text("{}")
    (root / ".env").write_text("should-never-be-exported")
    checkout = tmp_path / "checkout"
    native = checkout / "src/tau2/domains/retail/tools.py"
    native.parent.mkdir(parents=True)
    native.write_text("def source_tool():\n    return 1\n")
    snapshot = Snapshot(
        root, "retail", "a" * 40, {}, "policy", SCHEMAS, "state", "runtime", "manifest"
    )
    monkeypatch.setattr("expander.tool_adapter.load_snapshot", lambda *a: snapshot)
    result = export(root, checkout, tmp_path / "out")
    assert "README.md" in result["manifest"]["files"]
    with zipfile.ZipFile(result["archive"]) as archive:
        assert not any(name.endswith("/.env") for name in archive.namelist())
        assert not any(
            b"should-never-be-exported" in archive.read(name) for name in archive.namelist()
        )


def test_turn_and_code_counts_do_not_fabricate_model_tokens():
    code = '# header\nx = calculate(expression="2+3")\n\nresult = {"x": x}\n'
    stat = code_statistics(code)
    assert stat["physical_lines"] == 4 and stat["nonblank_noncomment_lines"] == 2
    assert stat["python_lexical_tokens"] > 0
    metrics = rollout_statistics(
        [
            {"action": {"kind": "program", "code": code}},
            {"action": {"kind": "message"}},
            {"action": {"kind": "finish"}},
        ]
    )
    assert metrics["action_turns"] == 3 and metrics["program_turns"] == 1
    assert metrics["message_turns"] == 1 and metrics["finish_turns"] == 1
    assert metrics["program_code_lines"] == 2 and metrics["program_model_tokens"] is None
    direct = rollout_statistics([{"action": {"kind": "tool", "tool": "calculate"}}])
    assert direct["program_code_lines"] == 0 and direct["direct_tool_turns"] == 1


def test_hash_character_in_multiline_string_is_not_a_comment():
    source = "text = '''\n# string content\n'''\n"
    assert code_statistics(source)["nonblank_noncomment_lines"] == 3
    result = rollout_statistics([{"action": {"kind": "program", "code": 17}}])
    assert result["program_turns"] == 1 and result["program_turns_without_valid_source"] == 1
