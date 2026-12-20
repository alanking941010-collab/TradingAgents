import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "trial", Path(__file__).resolve().parents[1] / "scripts/holdout_review.py"
)
assert spec and spec.loader
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)


@pytest.mark.parametrize("d", ["20261209", "20261215", "20261218", "20261222", "20261127"])
def test_exclude_seen_or_reserved(d):
    with pytest.raises(ValueError):
        trial.contract("AU", d)


def test_balanced_pairs():
    assert len(set(trial.DAYS)) == 4 and set(trial.DAYS).isdisjoint(trial.bench.DATES)
    for i in range(16):
        assert trial.order(i, 0) == trial.order(i, 1)[::-1]
    assert (
        trial.contract("CU", trial.DAYS[0]) == "CU2612" and trial.contract("CU", trial.DAYS[-1]) == "CU2701"
    )
    with pytest.raises(ValueError):
        trial.contract("ZN", trial.DAYS[0])


def test_preflight_before_network(tmp_path):
    f = tmp_path / "wrong"
    f.write_bytes(b"{}")
    with pytest.raises(ValueError):
        trial.design(f)
    plan = {"a": "day"}
    cases = {"t": {"question": "q"}}
    snapshot = trial.description(plan, cases)
    pin = trial.evidence.checksum(snapshot)
    for k, v in [("design", plan), ("preview", snapshot), ("inputs/t", cases["t"])]:
        trial.bench.dump(tmp_path / (k + ".json"), v)
    trial.validate(tmp_path, plan, cases, pin)
    with pytest.raises(ValueError):
        trial.validate(tmp_path, plan, cases, "replacement")
    with pytest.raises(ValueError):
        trial.validate(tmp_path, plan, {"t": {}}, pin)
    with pytest.raises(ValueError):
        trial.validate(tmp_path, {}, cases, pin)
    (tmp_path / "inputs/t.json").write_bytes(b"{}")
    with pytest.raises(ValueError):
        trial.validate(tmp_path, plan, cases, pin)


def test_missing_packets_count_and_cannot_rewrite(tmp_path):
    task = dict(product="CU", day=trial.DAYS[0], rep=0, sequence=trial.order(0, 0))
    item = dict(unavailable="missing")
    assert trial.run_pair(tmp_path, task, item) == 0
    rr = [trial.json.loads(p.read_bytes()) for p in tmp_path.rglob("result.json")]
    assert len(rr) == 2 and all(not r["attempts"] and r["status"] == "NO_PACKET" for r in rr)
    with pytest.raises(FileExistsError):
        trial.run_pair(tmp_path, task, item)
