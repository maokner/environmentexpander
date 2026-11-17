"""Process lifecycle and protocol tests with synthetic tools, without ML/network."""

import copy
import json
import sys

import pytest

from expander.environment import Tau2Environment
from expander.snapshots import Snapshot
from expander.tau_expansion import digest

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": "Synthetic test tool",
            "parameters": {"type": "object", "properties": {}},
        },
    }
    for name in ("read", "increment", "partial", "sleep", "huge", "probe", "crash", "bad_metadata")
]


@pytest.fixture
def factory(tmp_path, monkeypatch):
    state = {"counter": 0, "items": []}
    snapshot = Snapshot(
        tmp_path,
        "retail",
        "a" * 40,
        state,
        "Public test policy",
        TOOLS,
        digest(state),
        digest(state),
        "b" * 64,
    )
    monkeypatch.setattr("expander.environment.load_snapshot", lambda *a, **k: snapshot)
    script = tmp_path / "worker.py"
    script.write_text(
        """import hashlib,json,os,sys,time
from expander.environment_worker import bounded_observation
def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()
tools="""
        + repr(TOOLS)
        + """
state=None
for line in sys.stdin:
 m=json.loads(line)
 if m['operation']=='reset':
  state=m['state'];out={'state_hash':digest(state),'tools':tools}
 elif m['operation']=='state':out={'state':state,'state_hash':digest(state)}
 else:
  name=m['tool'];before=digest(state);error=False
  if name=='crash':os._exit(3)
  if name=='sleep':time.sleep(5)
  if name in ('increment','partial'):state['counter']+=m['arguments'].get('amount',1)
  if name=='partial':value={'error':'partial mutation'};error=True
  elif name=='probe':value={'secret_present':'EXPANDER_GATEWAY_API_KEY' in os.environ,'home_present':'HOME' in os.environ}
  elif name=='huge':value={'text':('quoted"\\n\\\\'*10000)}
  elif name=='read':value={'items':state['items'],'counter':state['counter']}
  else:value={'counter':state['counter']}
  if name not in {t['function']['name'] for t in tools}:value={'error':'Unknown tool'};error=True
  out={'observation':bounded_observation(value,512),'before':before,'after':digest(state),'error':error,'invoked':True}
  if name=='bad_metadata':out['before']='wrong'
 print(json.dumps({'ok':True,'request_id':m['_id'],**out}),flush=True)
"""
    )
    monkeypatch.setattr(
        Tau2Environment, "_worker_command", lambda self: [sys.executable, "-u", str(script)]
    )

    def create(mode="direct", limits=None, tool_guard=None):
        return Tau2Environment(tmp_path, tmp_path, mode=mode, limits=limits, tool_guard=tool_guard)

    return create, snapshot


def call(env, name, arguments=None):
    return env.step({"kind": "tool", "tool": name, "arguments": arguments or {}})


def test_reset_isolation_and_closure(factory):
    create, snapshot = factory
    original = copy.deepcopy(snapshot.state)
    with create() as first, create() as second:
        public = first.reset("Public request", seed=3)
        second.reset("Other request", seed=3)
        process = first._process
        assert set(public) == {"request", "policy", "tools", "interface", "action_schema", "limits"}
        assert str(snapshot.root) not in json.dumps(public)
        call(first, "increment", {"amount": 2})
        assert first.export_state()["counter"] == 2
        assert second.export_state()["counter"] == 0
        assert snapshot.state == original
        first.reset("Same request", seed=3)
        assert process.poll() is not None
        assert first.export_state() == original
        current = first._process
    assert current.poll() is not None


def test_direct_and_single_call_ptc_share_tool_semantics(factory):
    create, _ = factory
    with create() as direct, create("ptc") as ptc:
        direct.reset()
        ptc.reset()
        call(direct, "increment", {"amount": 2})
        ptc.step({"kind": "program", "code": "v = increment(amount=2)\nresult = {'value': v}"})
        direct.step({"kind": "finish", "answer": "Done"})
        ptc.step({"kind": "finish", "answer": "Done"})
        assert direct.export_state() == ptc.export_state()
        assert direct.result()["final_state_hash"] == ptc.result()["final_state_hash"]
        assert direct.result()["executed_tool_calls"] == ptc.result()["executed_tool_calls"] == 1
        assert direct.result()["reward"] is None
        assert ptc.result()["answer"] == "Done"


def test_program_failure_retains_prior_mutation_and_trace(factory):
    create, _ = factory
    with create("ptc") as env:
        env.reset()
        observation = env.step(
            {
                "kind": "program",
                "code": "a = increment(amount=1)\nb = increment(amount=1)\nresult = {}",
            }
        )
        assert "Tool call limit" in observation["observation"]["error"]
        assert env.export_state()["counter"] == 1
        env.step({"kind": "finish"})
        assert len(env.result()["trace"]) == 1
        assert env.result()["action_errors"] == 1


def test_program_tool_results_do_not_alias_worker_state(factory):
    create, _ = factory
    with create("ptc") as env:
        env.reset()
        reply = env.step(
            {"kind": "program", "code": "v = read()\nv['items'].append(7)\nresult = {'local': v}"}
        )
        assert reply["observation"]["local"]["items"] == [7]
        assert env.export_state()["items"] == []


def test_worker_receives_no_credentials_or_home(factory, monkeypatch):
    monkeypatch.setenv("EXPANDER_GATEWAY_API_KEY", "never-inherit-this")
    create, _ = factory
    with create() as env:
        env.reset()
        observation = call(env, "probe")["observation"]
        assert observation == {"secret_present": False, "home_present": False}


def test_timeout_kills_worker_and_reset_recovers(factory):
    create, _ = factory
    with create(limits={"tool_timeout": 0.1}) as env:
        env.reset()
        process = env._process
        reply = call(env, "sleep")
        assert reply["terminated"]
        assert env.result()["termination"] == "worker_timeout"
        assert env.result()["final_state_hash"] is None
        assert process.poll() is not None
        with pytest.raises(RuntimeError, match="unknown"):
            env.export_state()
        env.reset()
        assert env.export_state()["counter"] == 0


def test_deadline_also_bounds_a_worker_that_never_reads_input(factory, tmp_path, monkeypatch):
    create, snapshot = factory
    snapshot.state["large"] = "x" * 2_000_000
    script = tmp_path / "stall.py"
    script.write_text("import time\ntime.sleep(30)\n")
    monkeypatch.setattr(
        Tau2Environment, "_worker_command", lambda self: [sys.executable, str(script)]
    )
    with create(limits={"startup_timeout": 0.2}) as env:
        with pytest.raises(TimeoutError):
            env.reset()
        assert env._process is None


def test_output_and_transcript_limits_are_in_bytes(factory):
    create, _ = factory
    with create(limits={"observation_bytes": 512, "transcript_bytes": 4096}) as env:
        env.reset()
        reply = call(env, "huge")
        assert reply["observation"]["truncated"]
        assert len(json.dumps(reply["observation"], ensure_ascii=False).encode()) <= 512
        while not reply["terminated"]:
            reply = call(env, "huge")
        assert env.result()["termination"] == "transcript_limit"


def test_invalid_actions_are_bounded_and_exhaust_turns(factory):
    create, _ = factory
    with create(limits={"turns": 2}) as env:
        env.reset()
        env.step({"kind": "invented"})
        reply = env.step({"kind": "program", "code": "import os"})
        assert reply["terminated"]
        assert env.result()["termination"] == "turn_limit"
        assert env.result()["tool_attempts"] == 0
        with pytest.raises(RuntimeError, match="reset"):
            call(env, "read")


def test_partial_tool_error_keeps_actual_state(factory):
    create, _ = factory
    with create() as env:
        env.reset()
        assert "error" in call(env, "partial")["observation"]
        assert env.export_state()["counter"] == 1
        env.step({"kind": "finish"})
        assert env.result()["tool_errors"] == 1
        assert env.result()["trace"][0]["before"] != env.result()["trace"][0]["after"]


@pytest.mark.parametrize("tool", ["crash", "bad_metadata"])
def test_worker_failure_never_reports_a_known_final_state(factory, tool):
    create, _ = factory
    with create() as env:
        env.reset()
        process = env._process
        assert call(env, tool)["terminated"]
        assert env.result()["termination"] == "worker_error"
        assert env.result()["final_state_hash"] is None
        assert process.poll() is not None


def test_snapshot_artifact_tampering_fails_closed(tmp_path, monkeypatch):
    from expander.snapshots import FILES, VERSION, file_hash, load_snapshot

    monkeypatch.setattr("expander.snapshots.verify_checkout", lambda *a: tmp_path)
    for name in FILES:
        (tmp_path / name).write_text("{}")
    manifest = {
        "schema_version": VERSION,
        "domain": "retail",
        "source_revision": "a" * 40,
        "files": {name: file_hash(tmp_path / name) for name in FILES},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    (tmp_path / "expanded.json").write_text("tampered")
    with pytest.raises(ValueError, match="hash mismatch"):
        load_snapshot(tmp_path, tmp_path)


def test_export_hash_failure_closes_worker_and_marks_state_unknown(factory, monkeypatch):
    from expander.environment import WorkerError

    create, _ = factory
    with create() as env:
        env.reset()
        process = env._process
        monkeypatch.setattr(env, "_rpc", lambda *a, **k: {"state": {}, "state_hash": "wrong"})
        with pytest.raises(WorkerError, match="hash mismatch"):
            env.export_state()
        assert process.poll() is not None
        assert env.result()["final_state_hash"] is None


def test_finish_does_not_manufacture_task_success(factory):
    create, _ = factory
    with create() as env:
        env.reset("A task that has not been executed.")
        env.step({"kind": "finish", "answer": "I succeeded."})
        result = env.result()
        assert result["reward"] is None
        assert result["evaluation"] == "not_configured"
        assert result["executed_tool_calls"] == 0


@pytest.mark.parametrize("mode", ["direct", "ptc"])
def test_host_guard_blocks_mutation_before_worker_execution(factory, mode):
    create, _ = factory

    def guard(name, arguments):
        if name == "increment":
            raise ValueError("Explicit confirmation required")

    with create(mode, tool_guard=guard) as env:
        env.reset()
        action = {"kind": "tool", "tool": "increment", "arguments": {"amount": 7}}
        if mode == "ptc":
            action = {"kind": "program", "code": "v = increment(amount=7)\nresult = {'value': v}"}
        env.step(action)
        assert env.export_state()["counter"] == 0
        assert env.statistics()["policy_blocks"] == 1
        assert env.statistics()["executed_tool_calls"] == 0
        assert env.statistics()["tool_errors"] == 0
        assert env.trace_since()[0]["before"] == env.trace_since()[0]["after"]
