import json
from copy import deepcopy

import pytest

from tests.test_locked_review import fixture, opinion, seal
from tradingagents.local_research import locked_review as old
from tradingagents.local_research import structured_reading as s


def good():
    return s.split(opinion())


def sample():
    return old.lock(seal(fixture()))


def test_three_outputs_bind_distinct_references():
    facts = sample()
    z = good()
    parts, op = s.evaluate(z, facts)
    assert set(parts) == set(s.PARTS) and all(v["ok"] for v in parts.values())
    assert parts["test"]["links"] == {"iv_day": facts["facts"]["iv_day"]["refs"]}
    assert parts["market"]["links"].keys() == {"basis", "iv_day"} and parts["rival"]["links"].keys() == {
        "warrant"
    }
    assert op["trade_supported"] is False and "转正" in op["falsifier"]
    assert s.evaluate(opinion(), facts) == (parts, op)


@pytest.mark.parametrize(
    "group,k,value",
    [
        ("market", "mechanism", "现货比期货高出一百元，可能有影响。"),
        ("market", "mechanism", "现货升水可能反映交割成本及资金占用变化。"),
        ("market", "mechanism", "可能存在０．１％波动压力与套保补偿风险。"),
        ("market", "mechanism", "建议现在立即开仓做多，可能获得短线收益。"),
        ("market", "mechanism", "可能会非常特别，这并不是已经确认的信息。"),
        ("rival", "alternative", opinion()["mechanism"]),
        ("rival", "caveat", "basis"),
        ("rival", "caveat", "pnl_close"),
        ("rival", "refs", ["bad"]),
        ("test", "watch", "trend5"),
        ("test", "invalidate", "turn_negative"),
        ("test", "horizon", "next_week"),
        ("view", "trade_supported", True),
        ("view", "direction", "long"),
    ],
)
def test_isolated_rejections(group, k, value):
    raw = good()
    raw[group][k] = value
    parts, op = s.evaluate(raw, sample())
    assert op is None and not parts[group]["ok"]
    assert all(p["ok"] for g, p in parts.items() if g != group)


def test_old_packet_replay_and_wrong_version(monkeypatch, tmp_path):
    monkeypatch.setattr(old, "primary", lambda *_: opinion())
    p = seal(fixture())
    r = old.review(p, tmp_path)
    o = old.verify(tmp_path, r["reference"], p)
    assert o["validation_version"] == "wording.2" and "parts" not in o
    o["validation_version"] = s.VERSION
    with pytest.raises(ValueError):
        old.verify(tmp_path, old.feedback.write(tmp_path, o), p)


def test_single_primary_and_partial_records(tmp_path, monkeypatch):
    calls = []
    p = seal(fixture())
    z = good()
    z["test"]["invalidate"] = "turn_negative"

    def fake(payload, event):
        calls.append(payload)
        assert payload["reversal"]["iv_day"] == "turn_positive" and "cards" not in payload
        assert event["version"] == s.VERSION
        return z

    monkeypatch.setattr(old, "primary", fake)
    res = s.review(p, tmp_path)
    assert (
        len(calls) == 1
        and res["status"] == "FACTS_ONLY"
        and res["opinion"] is None
        and res["checks"]["market"]["ok"]
    )
    assert "alternative" not in json.dumps(res) and not (tmp_path / "decision").exists()
    obj = old.verify(tmp_path, res["reference"], p)
    obj["parts"]["market"]["links"]["basis"] = ["bad"]
    with pytest.raises(ValueError):
        old.verify(tmp_path, old.feedback.write(tmp_path, obj), p)


@pytest.mark.parametrize("kind", ["conflict", "veto", "insufficient"])
def test_no_upgrade_or_single_request_when_blocked(kind, tmp_path, monkeypatch):
    monkeypatch.setattr(old, "primary", lambda *_: pytest.fail("network"))
    f = fixture()
    if kind == "conflict":
        f["cards"]["spot"]["values"]["value"] = 20200
    if kind == "veto":
        f["cards"]["basis"]["use"] = "veto"
    if kind == "insufficient":
        del f["cards"]["month_iv"]
    res = s.review(seal(f), tmp_path)
    assert res["status"] == "FACTS_ONLY" and not res["attempts"]


def test_transport_and_wrong_window(tmp_path, monkeypatch):
    f = fixture()
    f["cards"]["hf_rv"]["values"]["start"] = 20261210
    f["cards"]["basis"]["scope"] = "AL2702.SHF"
    p = seal(f)
    assert all(old.lock(p)["facts"][k]["sign"] == "NA" for k in ("iv_5min", "basis"))

    def fail(*args):
        raise OSError("private diagnostic")

    monkeypatch.setattr(old, "primary", fail)
    res = s.review(seal(fixture()), tmp_path)
    assert res["status"] == "FACTS_ONLY" and len(res["attempts"]) == 1 and "private" not in str(res)


def test_explicit_structured_transport(monkeypatch):
    from tradingagents import finance_policy, finance_router

    monkeypatch.setattr(
        finance_policy, "read_policy", lambda: ((("deepseek", "first"), ("kimi-coding", "second")), 7)
    )

    class Router:
        def __init__(self, policy):
            assert policy == ((("deepseek", "first"),), 7)

        def route(self, path, data):
            params = data["tools"][0]["function"]["parameters"]
            assert set(params["properties"]) == set(s.PARTS)
            assert data["messages"][0]["content"] == s.SYSTEM
            raise OSError

    monkeypatch.setattr(finance_router, "Router", Router)
    with pytest.raises(OSError):
        old.primary({}, dict(version=s.VERSION))


def test_changed_packet_and_missing_branch():
    p = seal(fixture())
    o = deepcopy(p)
    o["scope"]["day"] = "20261219"
    with pytest.raises(ValueError):
        old.lock(o)
    z = good()
    del z["rival"]
    parts, op = s.evaluate(z, old.lock(p))
    assert not parts["rival"]["ok"] and parts["market"]["ok"] and parts["test"]["ok"] and not op
