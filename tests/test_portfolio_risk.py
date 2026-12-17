"""Deterministic portfolio risk integration, using synthetic quotes only."""

import datetime as dt
import json
import math
import os
import sqlite3
from contextlib import closing
from statistics import stdev

import pytest

from tradingagents.local_research import export_panel, render_brief, research, route
from tradingagents.local_research.identity import persist
from tradingagents.local_research.portfolio_risk import stressed

AT = "2026-12-17T11:00:00+08:00"
Q = "我的组合风险贡献、融资压力和再平衡"
CODES = ["600001.SH", "513310.SH", "600002.SH"]


@pytest.fixture
def case(tmp_path, monkeypatch):
    dest = tmp_path / "risk.db"
    account = tmp_path / "account.json"
    monkeypatch.setenv("TRADINGAGENTS_TUSHARE_DB", str(dest))
    dates = [
        (dt.date(2026, 12, 16) - dt.timedelta(days=i)).strftime("%Y%m%d")
        for i in range(95)
        if (dt.date(2026, 12, 16) - dt.timedelta(days=i)).weekday() < 5
    ][::-1]
    obj = {
        "snapshot_date": dates[-1],
        "known_at": "2026-12-16T21:00:00+08:00",
        "positions": [
            {
                "code": c,
                "kind": "etf" if k == 1 else "stock",
                "qty": qty,
                "own": qty,
                "financed": 0,
                "sector": sector,
                "theme_weights": tags,
            }
            for k, (c, qty, sector, tags) in enumerate(
                zip(
                    CODES,
                    [60, 30, 10],
                    ["PCB/A", "半导体设备", "PCB/B"],
                    [{"A": 1}, {"A": 0.2, "B": 0.5}, {}],
                )
            )
        ],
        "balance": {"cash": 100, "financing_debt": 600, "net_assets": 500, "market_value": 1000},
        "rebalance": {"cap": 0.45, "cost_bps": 10, "target_weights": dict(zip(CODES, [0.5, 0.25, 0.25]))},
    }
    with closing(sqlite3.connect(dest)) as db:
        db.execute("create table raw_trade_cal(exchange,cal_date,is_open,pretrade_date)")
        db.executemany(
            "insert into raw_trade_cal values('SSE',?,1,?)",
            [(v, dates[i - 1] if i else None) for i, v in enumerate(dates)],
        )
        for tbl in ("raw_daily", "raw_fund_daily"):
            db.execute("create table " + tbl + "(ts_code,trade_date,close,pre_close,vol,_ingested_at)")
        for i, c in enumerate(CODES):
            tbl = "raw_fund_daily" if i == 1 else "raw_daily"
            for j, d in enumerate(dates):
                r = [0.01 * (-1) ** j, 0.004 * ((j % 3) - 1), -0.005 * (-1) ** j][i]
                db.execute(
                    "insert into " + tbl + " values(?,?,?,?,?,?)",
                    (c, d, 10, 10 / (1 + r), 1000, "2026-12-16T19:00:00+08:00"),
                )
        db.commit()

        def run(q=Q, day=dates[-1]):
            db.commit()
            account.write_text(json.dumps(obj), encoding="utf8")
            os.utime(account, (1700000000, 1700000000))
            return research(q, AT, trade_date=day, account=account)

        yield obj, db, dates, run


def test_euler_matches_direct_and_retains_hedge(case):
    obj, db, dates, invoke = case
    p = invoke()
    r = p["data"]["portfolio_risk"]
    w = r["windows"]["60"]
    assert r["codes"] == CODES
    assert w["correlation"][0][2] == pytest.approx(-1) and w["risk_share"][2] < 0
    raw = [0.0055 * (-1) ** j + 0.0012 * ((j % 3) - 1) for j in range(len(dates) - 60, len(dates))]
    assert w["vol"] == pytest.approx(stdev(raw) * math.sqrt(252))
    assert sum(w["contribution"]) == pytest.approx(w["vol"]) and sum(
        w["sector_risk_share"].values()
    ) == pytest.approx(1)
    assert r["windows"]["20"]["first"] == dates[-20] and w["first"] == dates[-60]
    assert all(row["known_at"] <= AT for row in p["sources"])


def test_theme_nonoverlap_and_balances(case):
    obj, db, dates, invoke = case
    r = invoke()["data"]["portfolio_risk"]
    t = r["theme"]
    assert t["declared_weights"] == pytest.approx({"A": 0.66, "B": 0.15}) and t[
        "unknown_weight"
    ] == pytest.approx(0.19)
    assert sum(t["proxy"]["weights"].values()) == pytest.approx(1) and r["industry"]["hhi"] == pytest.approx(
        0.46
    )
    obj["positions"][1]["theme_weights"] = {"A": 1, "B": 0.01}
    p = invoke()
    assert p["status"] == "NEEDS_INPUT" and not p["data"]


def test_credit_stress_and_rebalance(case):
    obj, db, dates, invoke = case
    r = invoke()["data"]["portfolio_risk"]
    shock = r["stress"]["uniform"][1]
    assert (
        shock["net_assets_after"] == 400
        and shock["net_loss_fraction"] == 0.2
        and shock["leverage_after"] == 2.25
    )
    assert shock["simple_asset_to_debt"] == pytest.approx(1000 / 600)
    assert r["stress"]["rate_plus_100bp_30d_cny"] == 0.49
    plans = r["rebalance"]["scenarios"]
    assert plans["specified"]["one_way_turnover"] == pytest.approx(0.15)
    assert plans["specified"]["separate_cost_cny"] == 0.30 and max(plans["capped"]["weights"]) <= 0.45 + 1e-12
    for p in plans.values():
        assert sum(p["weights"]) == pytest.approx(1) and sum(p["delta_weight"]) == pytest.approx(0, abs=1e-12)
        assert p["buys_cny"] == p["sales_cny"] and sum(p["risk"]["risk_share"]) == pytest.approx(1)
    assert plans["current"]["risk"]["vol"] == pytest.approx(r["windows"]["60"]["vol"])


def test_stale_marks_do_not_use_old_debt(case):
    obj, db, dates, invoke = case
    obj["snapshot_date"] = dates[-2]
    r = invoke()["data"]["portfolio_risk"]
    shock = r["stress"]
    assert (
        shock["historical_snapshot_only"]["date"] == dates[-2]
        and shock["uniform"][0]["net_assets_after"] is None
    )
    assert shock["rate_plus_100bp_30d_cny"] is None and shock["uniform"][0]["simple_asset_to_debt"] is None
    assert stressed(1000, {"net_assets": 100}, 0.2)["leverage_after"] is None


@pytest.mark.parametrize("bad", ["negative", "excess", "missing", "cost", "cap"])
def test_invalid_policy(case, bad):
    obj, db, dates, invoke = case
    cfg = obj["rebalance"]
    if bad == "negative":
        cfg["target_weights"][CODES[0]] = -1
    if bad == "excess":
        cfg["target_weights"][CODES[2]] = 0.5
    if bad == "missing":
        cfg["target_weights"].pop(CODES[0])
    if bad == "cost":
        cfg["cost_bps"] = -10
    if bad == "cap":
        cfg["cap"] = 0
    assert invoke()["status"] == "NEEDS_INPUT"


def test_gap_and_delayed_data(case):
    obj, db, dates, invoke = case
    db.execute("delete from raw_daily where ts_code=? and trade_date=?", (CODES[0], dates[-31]))
    r = invoke()["data"]["portfolio_risk"]
    assert set(r["windows"]) == {"20"}
    db.execute(
        "update raw_fund_daily set _ingested_at='2026-12-18T20:00:00' where trade_date=?", (dates[-7],)
    )
    p = invoke()
    assert not p["data"]["portfolio_risk"]["windows"] and "INSUFFICIENT_ALIGNED_RETURNS" in p["limits"]
    assert p["data"]["portfolio_risk"]["rebalance"]["scenarios"]["equal_weight"]["risk"] is None


def test_zero_variance_and_infeasible_cap(case):
    obj, db, dates, invoke = case
    for tbl in ("raw_daily", "raw_fund_daily"):
        db.execute("update " + tbl + " set pre_close=close")
    obj["rebalance"]["cap"] = 0.15
    p = invoke()
    r = p["data"]["portfolio_risk"]
    assert "ZERO_PORTFOLIO_VARIANCE" in p["limits"]
    assert r["windows"]["60"]["correlation"][0][1] is None and r["windows"]["60"]["risk_share"] is None
    assert r["rebalance"]["scenarios"]["capped"]["status"] == "INFEASIBLE_CAP"


def test_scope_and_replay(case, tmp_path):
    obj, db, dates, invoke = case
    p = invoke()
    state = tmp_path / "state"
    persist(p, state, note="risk")
    assert persist(invoke(), state, resume=True)["local_state"]["notes"] == ["risk"]
    db.execute("update raw_daily set pre_close=9 where trade_date=?", (dates[-3],))
    changed = invoke()
    with pytest.raises(ValueError):
        persist(changed, state, resume=True)
    with pytest.raises(ValueError):
        render_brief(p)
    with pytest.raises(ValueError):
        export_panel(p, tmp_path / "bad")
    assert "portfolio_risk" not in invoke("我的组合")["data"]
    assert (
        route("风险贡献", AT)["modules"] == ["portfolio"]
        and research("再平衡", AT)["status"] == "NEEDS_INPUT"
    )


def test_all_missing_day(case):
    obj, db, dates, invoke = case
    for tbl in ("raw_daily", "raw_fund_daily"):
        db.execute("delete from " + tbl + " where trade_date=?", (dates[-17],))
    p = invoke()
    assert not p["data"]["portfolio_risk"]["windows"]
    assert "INSUFFICIENT_ALIGNED_RETURNS" in p["limits"]


@pytest.mark.parametrize("mode", ["halt", "bad_price", "duplicate", "missing_calendar", "broken_calendar"])
def test_missing_history_gates(case, mode):
    obj, db, dates, invoke = case
    if mode == "halt":
        db.execute("update raw_fund_daily set vol=0 where trade_date=?", (dates[-12],))
    if mode == "bad_price":
        db.execute("update raw_daily set pre_close=NULL where trade_date=?", (dates[-2],))
    if mode == "duplicate":
        db.execute("insert into raw_fund_daily select * from raw_fund_daily where trade_date=?", (dates[-4],))
    if mode == "missing_calendar":
        db.execute("drop table raw_trade_cal")
    if mode == "broken_calendar":
        db.execute("delete from raw_trade_cal where cal_date=?", (dates[-4],))
    packet = invoke()
    risk = packet["data"]["portfolio_risk"]
    assert not risk["windows"] and risk["comparison_window"] is None
    assert risk["stress"]["uniform"][1]["net_assets_after"] == 400
    assert risk["rebalance"]["scenarios"]["current"]["risk"] is None


def test_reject_unavailable_snapshot_before_risk(case):
    obj, db, dates, invoke = case
    obj.pop("known_at", None)
    p = invoke()
    assert p["status"] == "NEEDS_INPUT" and p["limits"] == ["ACCOUNT_NOT_VISIBLE"] and not p["data"]
    obj["known_at"] = "2026-12-18T10:00:00+08:00"
    assert invoke()["limits"] == ["ACCOUNT_NOT_VISIBLE"]


def test_portfolio_vol_is_not_a_request_for_options(case):
    obj, db, dates, invoke = case
    p = invoke("我的组合波动率和风险贡献")
    assert p["modules"] == ["portfolio"] and "60" in p["data"]["portfolio_risk"]["windows"]
    assert invoke("组合隐含波动率与期权保护")["modules"] == ["portfolio", "options"]
