import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from expander import model_cli
from expander.database import backup, connect
from expander.examples import create_example
from expander.ptc.demo import Program, Programs, reference_program, run, tasks, verify
from expander.ptc.program import execute
from expander.ptc.tools import RentalTools


@pytest.fixture
def rental(tmp_path):
    source = create_example("car-rental", tmp_path / "source")
    return source / "seed.sqlite"


def test_availability_overlap_boundaries_cancellation_and_pricing(rental):
    tools = RentalTools(rental)
    assert tools.search_vehicles("van", 200, "2026-11-11", "2026-11-13") == []
    assert tools.search_vehicles("van", 200, "2026-11-09", "2026-11-10")[0]["id"] == 1
    assert tools.search_vehicles("van", 200, "2026-11-12", "2026-11-14")[0]["id"] == 1
    with pytest.raises(ValueError, match="unavailable"):
        tools.book_vehicle(1, "2026-11-11", "2026-11-12")
    with connect(rental) as db:
        db.execute("UPDATE bookings SET status='cancelled' WHERE id=1")
    booking = tools.book_vehicle(1, "2026-11-10", "2026-11-12")
    assert booking["id"] == 2
    assert tools.quote_rental(1, "2026-11-10", "2026-11-12")["total"] == 380
    with pytest.raises(ValueError, match="end_date"):
        tools.book_vehicle(1, "2026-11-12", "2026-11-12")


def test_competing_reservations_cannot_double_book(rental):
    def reserve():
        try:
            return RentalTools(rental).book_vehicle(2, "2026-11-10", "2026-11-12")
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reserve(), range(2)))
    assert sum(r is not None for r in results) == 1


@pytest.mark.parametrize(
    "code",
    [
        "import os",
        "result = __import__('os')",
        "result = options.__class__",
        "while True: pass",
        "result = [x for x in []]",
        "result = book_vehicle(**{})",
    ],
)
def test_program_rejects_unsupported_python(rental, code):
    with pytest.raises((ValueError, KeyError)):
        execute(code, RentalTools(rental))


def test_verifier_rejects_fabricated_result_wrong_total_and_wrong_booking(rental, tmp_path):
    task = tasks()[0]
    case = tmp_path / "case.sqlite"
    backup(rental, case)
    assert not verify(rental, case, task, {"status": "booked", "booking_id": 1, "total": 1}, [])[
        "passed"
    ]
    tools = RentalTools(case)
    result = execute(reference_program(task), tools)
    assert verify(rental, case, task, result, tools.trace)["passed"]
    assert not verify(rental, case, task, {**result, "total": 1}, tools.trace)["passed"]
    with connect(case) as db:
        db.execute("UPDATE bookings SET end_date='2026-11-14' WHERE id=?", (result["booking_id"],))
    assert not verify(rental, case, task, result, tools.trace)["passed"]


def test_no_match_verifier_rejects_false_negative_and_noop(rental):
    no_match = tasks()[4]
    tools = RentalTools(rental)
    result = execute(reference_program(no_match), tools)
    assert verify(rental, rental, no_match, result, tools.trace)["passed"]
    assert not verify(rental, rental, no_match, None, [])["passed"]
    assert not verify(rental, rental, tasks()[0], result, tools.trace)["passed"]


def test_demo_model_export_replay_and_scripted_provenance(tmp_path, monkeypatch):
    calls = []

    def fake_call(*args, **kwargs):
        calls.append(kwargs)
        return Programs(
            programs=[Program(task_id=t["id"], code=reference_program(t)) for t in tasks()]
        )

    monkeypatch.setattr(model_cli, "call", fake_call)
    report = run(tmp_path / "model")
    assert len(calls) == 1
    assert report["passed"] == report["noop_rejected"] == report["training_candidates"] == 6
    assert report["dataset"]["overlapping_confirmed_bookings"] == 0
    candidates = [
        json.loads(line)
        for line in (tmp_path / "model/training-candidates.jsonl").read_text().splitlines()
    ]
    assert len(candidates) == 6
    assert all(c["provenance"]["program"] == "model" for c in candidates)
    assert all(c["tools"][0]["function"]["name"] == "execute_python" for c in candidates)
    assert (tmp_path / "model/demo.md").exists()
    replayed = run(tmp_path / "replayed", replay=tmp_path / "model")
    assert replayed["passed"] == 6 and replayed["mode"] == "replay"
    assert len(calls) == 1
    scripted = run(tmp_path / "scripted", scripted=True)
    assert scripted["passed"] == 6 and scripted["training_candidates"] == 0
    assert (tmp_path / "scripted/training-candidates.jsonl").read_text() == ""
    assert len(calls) == 1
    with pytest.raises(ValueError, match="model-generated"):
        run(tmp_path / "bad-replay", replay=tmp_path / "scripted")


def test_failed_model_programs_are_retained_but_not_exported(tmp_path, monkeypatch):
    monkeypatch.setattr(
        model_cli,
        "call",
        lambda *args, **kwargs: Programs(
            programs=[
                Program(task_id=t["id"], code="result = {'status': 'no_match'}") for t in tasks()
            ]
        ),
    )
    report = run(tmp_path / "failed")
    assert report["passed"] == report["training_candidates"] == 0
    assert len((tmp_path / "failed/trajectories.jsonl").read_text().splitlines()) == 6
    assert (tmp_path / "failed/training-candidates.jsonl").read_text() == ""
