import datetime as dt
from copy import deepcopy

import pytest

from tradingagents.local_research import forward_evaluation as f
from tradingagents.local_research.iv_verification import price


def schedule():
    start = dt.date(2026, 11, 1)
    return {
        x.strftime("%Y%m%d"): (int(x.weekday() < 5), "2026-10-20T00:00:00+08:00")
        for i in range(70)
        for x in [start + dt.timedelta(days=i)]
    }


def test_night_auction_and_reservation():
    at = "2026-12-20T20:00:00+08:00"
    days, w, deadline = f.plan_days(schedule(), at, "CU")
    assert (
        days[-1] == "20261218"
        and w == ["20261222", "20261223", "20261224", "20261225"]
        and deadline == f.stamp("20261221", "20:55:00")
    )
    assert f.plan_days(schedule(), at, "AU")[1] == ["20261223", "20261224", "20261225", "20261228"]
    assert f.plan_days(schedule(), deadline, "CU")[1][0] == "20261223"
    cal = schedule()
    del cal["20261223"]
    with pytest.raises(ValueError):
        f.plan_days(cal, at, "AL")


def test_proper_score():
    assert f.brier([1, 0, 0], 0) == 0 and f.brier([1, 0, 0], 1) == 2 and f.brier([0.5, 0.5, 0], 0) == 0.5
    assert [f.bucket(x, 1) for x in [-1.1, -1, 0, 1, 1.1]] == [0, 1, 1, 1, 2]
    for p in [[0.3, 0.3, 0.3], [-0.1, 0.1, 1], [True, 0, 0], [float("nan"), 0.5, 0.5]]:
        with pytest.raises(ValueError):
            f.brier(p, 1)
    assert f.exposure(None) is None and f.exposure([0.3, 0.3, 0.4]) == 0 and f.exposure([0.5, 0.2, 0.3]) == -1


def test_duplicate_and_changed_pin(tmp_path):
    p = tmp_path / "x"
    a = f.write_once(p, {"x": 1})
    assert f.read_pin(p, a) == {"x": 1}
    with pytest.raises(FileExistsError):
        f.write_once(p, {})
    with pytest.raises(ValueError):
        f.read_pin(p, "a" * 64)


def sample():
    days = ["20261222", "20261223", "20261224", "20261225"]
    code = "AL2702"
    p = dict(symbol=code, dates=days, expiry="20270125", frozen_iv_pct=20, bands=f.pr.bands(0.2))
    arm = dict(payload=p, remaining=18, strike=20000, baseline={k: [0.2, 0.2, 0.6] for k in f.pr.AXES})
    a = dict(items={k: dict(status="FORECAST", prob=[0.6, 0.2, 0.2], confidence="medium") for k in f.pr.AXES})
    rows = []
    for i, (day, s) in enumerate(zip(days, [20000, 20500, 20000, 20100])):
        legs = {}
        n = 21 - i
        for cp in "CP":
            v = price(s, 20000, n / 252, 0.20 + i * 0.01, 1 if cp == "C" else -1)
            legs[cp] = dict(close=v, settle=v, known=f.stamp(day), vol=3, code=code + cp + "20000.SHF")
        rows.append(
            dict(
                day=day,
                code=code,
                expiry=p["expiry"],
                close=s,
                settle=s,
                known=f.stamp(day),
                iv=0.2 + i * 0.01,
                n=n,
                legs=legs,
                issues=[],
            )
        )
    return arm, a, rows, f.stamp(days[-1])


def test_ledger_and_missing_leg():
    arm, a, rows, cut = sample()
    r = f.evaluate(arm, a, rows, cut)
    z = r["paths"]["close"]
    assert r["scores"]["iv"]["value"] == pytest.approx(3)
    assert (
        r["scores"]["rv"]["label"] == 2
        and z["net"]["model"] == z["seller"]["net"]
        and z["net"]["baseline"] == z["buyer"]["net"]
    )
    b = z["buyer"]
    assert b["path"][-1]["hedge"] == 0 and b["fees"] == 600 + 75 * sum(abs(y["rebalance"]) for y in b["path"])
    assert sum(b["greeks"].values()) == pytest.approx(b["net"]) and b["net"] == pytest.approx(
        b["option"] + b["futures"] - b["fees"]
    )
    assert b["net"] + z["seller"]["net"] == pytest.approx(-2 * b["fees"])
    assert f.summary({"AL": r})["iv"]["paired"] == 1
    del rows[2]["legs"]["P"]
    a["items"]["rv"]["prob"] = None
    r = f.evaluate(arm, a, rows, cut)
    assert (
        not r["paths"]["close"]
        and r["scores"]["rv"]["model"] is None
        and not f.summary({"AL": r})["rv"]["paired"]
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("code", "AU2702"),
        ("expiry", "20261225"),
        ("day", "20261224"),
        ("known", "2027-01-01T15:00:00+08:00"),
        ("n", 0),
    ],
)
def test_wrong_contract_time(field, value):
    arm, a, rows, cut = sample()
    rows[1][field] = value
    with pytest.raises(ValueError):
        f.evaluate(arm, a, rows, cut)


def test_no_early_score(monkeypatch):
    arm, a, rows, cut = sample()
    with pytest.raises(ValueError):
        f.evaluate(arm, a, rows, f.stamp("20261224"))
    monkeypatch.setattr(f, "verify", lambda *_: ({"arms": {"AL": arm}}, {"AL": a}))
    monkeypatch.setattr(f.feedback, "stamp", lambda: f.stamp("20261224"))
    monkeypatch.setattr(f, "_connect", lambda *_: pytest.fail("premature read"))
    got = f.score(None, None)
    assert got["results"]["AL"]["status"] == "PENDING" and got["summary"]["price"]["paired"] == 0


def test_stale_cut(monkeypatch):
    cal = schedule()
    cut = "2026-12-20T12:00:00+08:00"
    days, w, deadline = f.plan_days(cal, cut, "CU")
    a = dict(
        payload=dict(symbol="CU2702", expiry="20270108"),
        history=[dict(day=d, n=f.term(cal, d, "20270108")[0]) for d in days],
        deadline=deadline,
        remaining=f.term(cal, w[-1], "20270108")[0],
    )
    plan = dict(
        arms={m: deepcopy(a) for m in f.UNIVERSE}, calendar=cal, cut=cut, source=f.pins(), rule=f.RULE
    )
    monkeypatch.setattr(f, "design", lambda *args: {})
    with pytest.raises(ValueError, match="stale"):
        f.verify_plan(plan, f.stamp("20261220"), live=True)
