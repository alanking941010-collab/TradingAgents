import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "locked_run", Path(__file__).resolve().parents[1] / "scripts/locked_benchmark.py"
)
assert spec and spec.loader
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


def test_changed_protocol_cannot_replay(tmp_path):
    b.old.dump(tmp_path / "protocol.json", {"cases": {}})
    with pytest.raises(ValueError, match="original protocol"):
        b.inputs(tmp_path)


def test_only_fresh_pinned_runs(tmp_path, monkeypatch):
    used = []

    def fake(root, k, i, item):
        used.append((k, i))
        return i == 0

    monkeypatch.setattr(b.engine, "lock", lambda p: p)
    b.old.dump(tmp_path / "preview/demo.json", {})
    monkeypatch.setattr(b, "run_case", fake)
    plan = dict(baseline=b.BASELINE)
    c = {"demo": {"packet": {}}}
    pin = b.digest(b.encoded(plan))
    b.old.dump(tmp_path / "protocol.json", plan)
    with pytest.raises(ValueError):
        b.launch(tmp_path, c, plan, "wrong", 1)
    with pytest.raises(ValueError):
        b.launch(tmp_path, c, dict(plan, changed=True), pin, 1)
    assert not used and b.launch(tmp_path, c, plan, pin, 1) == 2
    with pytest.raises(FileExistsError):
        b.launch(tmp_path, c, plan, pin, 1)
    assert used == [("demo", 0), ("demo", 1)]


def test_failed_explanation_is_not_a_completed_answer(tmp_path, monkeypatch):
    facts = {k: dict(sign="NEG", refs=["a"]) for k in b.old.TASKS}
    monkeypatch.setattr(b.engine, "review", lambda *a: dict(reference="ref", status="FACTS_ONLY"))
    monkeypatch.setattr(
        b.engine,
        "verify",
        lambda *a: dict(
            locked=dict(facts=facts),
            opinion=None,
            status="FACTS_ONLY",
            attempts=[],
            error="simulated",
            elapsed_s=0,
        ),
    )
    assert not b.run_case(tmp_path, "k", 0, dict(packet=dict(packet_id="id"), question="q"))
    result = b.json.loads((tmp_path / "cells/k/0/result.json").read_bytes())
    assert result["answer"] is None and result["program"] == facts
    assert not any(v["verified"] for v in b.old.score(result["answer"], facts).values())
