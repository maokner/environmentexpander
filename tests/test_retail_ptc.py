import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from expander.ptc.program import execute
from expander.retail_ptc import Decision, Episode, prepare, replay, state_hash


@pytest.fixture
def scenario(tmp_path):
    source = Path(__file__).parents[1] / "runs/benchmark-retail-114-v3-diverse"
    if not source.exists():
        pytest.skip("Versioned retail source snapshot required")
    pytest.importorskip("litellm")
    root = tmp_path / "ptc-comparison"
    prepare(source, root)
    return root


def discovery(episode):
    return Decision(
        kind="program",
        code=(
            f"uid=find_user_id_by_email(email={episode.scenario['email']!r})\n"
            "user=get_user_details(user_id=uid)\npending=[]\ntotal=0\n"
            "for oid in user['orders']:\n"
            "    order=get_order_details(order_id=oid)\n"
            "    if order['status']=='pending':\n"
            "        pending.append(oid)\n"
            "        for payment in order['payment_history']:\n"
            "            total += payment['amount']\n"
            "result={'pending':pending,'total':round(total,2)}"
        ),
    )


def test_scenario_keeps_source_and_seed_records_and_checks_real_execution(scenario):
    episode = Episode(scenario)
    source = json.loads((Path(episode.scenario["source"]) / "expanded.json").read_text())
    for table, rows in source.items():
        for key, value in rows.items():
            if (table, key) != ("users", episode.scenario["user_id"]):
                assert episode.data[table][key] == value
    output = episode.act(discovery(episode), "ptc")
    assert set(output["pending"]) == episode.pending
    assert output["total"] == episode.refund_cents / 100
    assert episode.data == episode.initial
    ids = sorted(episode.pending)
    confirmation = Decision(
        kind="message",
        message="Cancel " + ", ".join(ids) + " for ordered by mistake?",
        order_ids=ids,
    )
    episode.act(confirmation, "ptc")
    assert episode.confirmed == episode.pending
    cancellation = Decision(
        kind="program",
        code=(
            f"ids={ids!r}\ncancelled=[]\n"
            "for oid in ids:\n"
            "    order=cancel_pending_order(order_id=oid,reason='ordered by mistake')\n"
            "    cancelled.append(order['order_id'])\n"
            "result={'cancelled':cancelled}"
        ),
    )
    episode.act(cancellation, "ptc")
    finish = Decision(
        kind="finish", message="Cancelled.", order_ids=ids, refund_total=output["total"]
    )
    episode.act(finish, "ptc")
    assert episode.inspect_outcome(finish)["passed"]
    (scenario / "ptc").mkdir()
    from expander.engine import dump

    dump(
        scenario / "ptc/report.json",
        {"transcript": episode.transcript, "final_hash": state_hash(episode.data)},
    )
    assert replay(scenario, "ptc")["matches_recorded_state"]
    from expander.server import create_app

    with TestClient(create_app(scenario.parent / "web", benchmark_run=scenario.parent)) as client:
        info = client.get("/api/benchmark/ptc-comparison").json()
        assert info["available"] and info["conditions"]["ptc"]["status"] == "complete"
        assert client.post("/api/benchmark/ptc-comparison/ptc/replay").json()["outcome"]["passed"]
        assert client.post("/api/benchmark/ptc-comparison/wrong/replay").status_code == 404
        assert client.get("/api/benchmark/ptc-comparison/download/scenario.json").status_code == 200
        assert client.get("/api/benchmark/ptc-comparison/download/secrets.json").status_code == 404
    assert json.loads((scenario / "initial.json").read_text()) == episode.initial


def test_guards_reject_auth_bypass_premature_mutation_and_partial_confirmation(scenario):
    episode = Episode(scenario)
    initial = copy.deepcopy(episode.data)
    key = min(episode.pending)
    assert episode.call("get_order_details", {"order_id": key}).startswith("Error:")
    episode.act(discovery(episode), "ptc")
    assert episode.call(
        "cancel_pending_order", {"order_id": key, "reason": "ordered by mistake"}
    ).startswith("Error:")
    episode.act(
        Decision(kind="message", message=f"Cancel {key} for ordered by mistake?", order_ids=[key]),
        "ptc",
    )
    assert not episode.confirmed
    assert episode.call("get_user_details", {"user_id": "someone_else"}).startswith("Error:")
    assert episode.data == initial
    fake = Decision(
        kind="finish", order_ids=sorted(episode.pending), refund_total=episode.refund_cents / 100
    )
    assert not episode.inspect_outcome(fake)["passed"]


class NoTools:
    def call(self, name, arguments):
        raise AssertionError("No tool calls expected")


def test_bounded_interpreter_supports_local_processing_and_enforces_shared_loop_budget():
    code = "rows=[{'status':'pending','amount':4},{'status':'delivered','amount':6}]\nselected=[]\ntotal=0\nfor row in rows:\n    if row.get('status')=='pending':\n        selected.append(row)\n        total += row['amount']\nresult={'count':len(selected),'total':round(total,2)}"
    assert execute(code, NoTools(), extended=True) == {"count": 1, "total": 4}
    with pytest.raises(ValueError, match="iteration limit"):
        execute(
            "for x in [1,2,3]:\n    for y in [1,2,3]:\n        z=1\nresult={}",
            NoTools(),
            extended=True,
            max_iterations=5,
        )
    with pytest.raises(ValueError):
        execute(code, NoTools())


@pytest.mark.parametrize(
    "code",
    [
        "import os\nresult={}",
        "result={'v':__import__('os')}",
        "result={'v':{}.__class__}",
        "x=[]\nx.extend([1])\nresult={}",
        "while True: pass\nresult={}",
        "result={'v':[x for x in [1]]}",
        "x='a'+'b'\nresult={}",
    ],
)
def test_extended_interpreter_rejects_unsupported_syntax(code):
    with pytest.raises((ValueError, KeyError, AssertionError)):
        execute(code, NoTools(), extended=True)
