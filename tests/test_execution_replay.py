"""Synthetic controls only. Never emit them into reported market results."""

from copy import deepcopy

import pytest

from tradingagents.local_research import execution_replay as e

D = ["20261217", "20261218"]
CUT = "2026-12-19T07:15:31+08:00"


def sample():
    rows = []
    for d in D:
        t = "2026-12-" + d[-2:] + "T14:59:"
        z: dict = dict(decision=t + "59+08:00", day=d)
        for k, m in [("F", 20000), ("C", 300), ("P", 300)]:
            z[k] = dict(
                code="AL2701" + ("" if k == "F" else k + "20000") + ".SHF",
                bid=m - 1,
                ask=m + 1,
                bid_size=20,
                ask_size=20,
                volume=40,
                exchange_time=t + "58+08:00",
                received_time=t + "58.500+08:00",
                multiplier=5,
            )
        rows.append(z)
    return rows


def check(rows, **kw):
    return e.replay("AL2701", 20000, D, 5, rows, basis="quotes", cutoff=CUT, **kw)


@pytest.mark.parametrize("side", [1, -1])
def test_quote_proxy_and_pnl(side):
    z = check(sample(), side=side, option_impact=0.5)
    assert z["execution_allowed"] is False and z["status"] == "QUOTE_PROXY"
    assert (
        z["slippage"] == 300 and z["fees"] == 600 and z["net"] == -900 and z["stress_cny"] == [0, -900, -1800]
    )
    assert abs(sum(z["points"].values()) - z["net_points"]) < 1e-9
    assert z["path"][-1]["hedge"] == 0


@pytest.mark.parametrize(
    "key,val",
    [
        ("code", "AL2702C20000.SHF"),
        ("multiplier", 15),
        ("bid", 0),
        ("bid", 302),
        ("ask", 350),
        ("ask_size", 9),
        ("volume", 0),
        ("volume", None),
        ("bid_size", None),
        ("exchange_time", None),
        ("exchange_time", "2026-12-17T14:59:56+08:00"),
        ("exchange_time", "2026-12-17T15:00:00+08:00"),
        ("received_time", "2026-12-17T15:00:00+08:00"),
        ("received_time", "2026-12-17T14:59:57+08:00"),
        ("exchange_time", "2026-12-17T14:59:58"),
    ],
)
def test_block_missing_or_mismatched_inputs(key, val):
    rows = sample()
    rows[0]["C"][key] = val
    with pytest.raises(ValueError):
        check(rows)


def test_skew_and_parity_and_volume():
    rows = sample()
    rows[0]["F"]["exchange_time"] = "2026-12-17T14:59:57+08:00"
    rows[0]["P"]["exchange_time"] = "2026-12-17T14:59:58.300+08:00"
    with pytest.raises(ValueError, match="ASYNCHRONOUS"):
        check(rows)
    rows = sample()
    rows[0]["F"].update(bid=20100, ask=20102)
    with pytest.raises(ValueError, match="PARITY"):
        check(rows)
    x = deepcopy(rows[0]["F"])
    x.update(bid_size=1, ask_size=5)
    assert e.cost(x, 3, 5, 0, 2) == (15, 6)
    with pytest.raises(ValueError, match="THIN_TRADE"):
        e.cost(x, -3, 5, 0, 2)
    with pytest.raises(ValueError):
        check(sample(), option_fee=-1)


def test_actual_hedge_direction_and_exit():
    rows = sample()
    rows[0]["C"].update(bid=499, ask=501)
    rows[0]["P"].update(bid=99, ask=101)
    rows[0]["F"].update(bid=20399, ask=20401)
    buy = check(rows)
    sell = check(rows, side=-1)
    assert buy["path"][0]["hedge"] < 0 and buy["path"][0]["hedge"] == -sell["path"][0]["hedge"]
    assert buy["futures"] > 0 and abs(buy["net"] + sell["net"] + 2 * (buy["fees"] + buy["slippage"])) < 1e-6
    rows[0]["F"]["bid_size"] = 1
    with pytest.raises(ValueError, match="THIN_TRADE"):
        check(rows)


def test_refuse_mixed_basis_and_future_marks():
    marks = [
        dict(symbol="AL2701", strike=20000, day=d, basis="close", F=20000, C=300, P=300, known_at=CUT)
        for d in D
    ]
    z = e.replay("AL2701", 20000, D, 5, marks, basis="close", cutoff=CUT)
    assert z["status"] == "MARK_ONLY" and not z["execution_allowed"]
    for pair in [dict(basis="settle"), dict(known_at="2026-12-20T07:00:00+08:00"), dict(strike=21000)]:
        with pytest.raises(ValueError):
            e.replay("AL2701", 20000, D, 5, [dict(marks[0], **pair), marks[1]], basis="close", cutoff=CUT)
