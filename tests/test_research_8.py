"""Regression examples for same-delivery option pricing, vintage cutoffs and self-financing PnL."""

import math
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from tests.test_research_equities import market as market  # pytest fixture re-export

from tests.test_options_phase12_replay import _insert_review_day
from tests.test_options_phase18b_replay_performance import _insert_second_review_day
from tradingagents.local_research import export_panel, research, route, using_request
from tradingagents.local_research.store import _stamp
from tradingagents.options.analytics import analyze_option_chain
from tradingagents.options.data_loader import load_option_chain_snapshot
from tradingagents.options.hedge import Costs, marks_for_day
from tradingagents.options.replay import build_option_strategy_replay
from tradingagents.options.scenarios import build_option_strategy_scenarios

D = "20260501"


def change(path, query, args=()):
    with closing(sqlite3.connect(path)) as c:
        c.execute(query, args)
        c.commit()


def test_individual_and_whole_chain_use_exact_month(shfe_options_db):
    report = analyze_option_chain("CU", D)
    rows = {r.quote.ts_code: r for r in report.options}
    for code, f in [("CU2606.SHF", 80500), ("CU2607.SHF", 81200)]:
        single = analyze_option_chain(code, D)
        assert single.underlying_symbol == code and single.underlying_price == f
        for r in single.options:
            assert (
                r.quote.paired_forward == f
                and r.implied_volatility == rows[r.quote.ts_code].implied_volatility
            )
            assert r.greeks == rows[r.quote.ts_code].greeks
            with closing(sqlite3.connect(shfe_options_db)) as db:
                n = db.execute(
                    "select count(*) from trade_calendar where cal_date>? and cal_date<=? and is_open=1",
                    (D, r.quote.maturity_date.replace("-", "")),
                ).fetchone()[0]
            assert r.time_to_expiry == pytest.approx(n / 252)
    change(shfe_options_db, "delete from futures_daily where ts_code='CU2607.SHF'")
    with pytest.raises(ValueError):
        analyze_option_chain("CU", D)
    assert analyze_option_chain("CU2606.SHF", D).underlying_price == 80500


def test_no_unseen_or_ambiguous_inputs(shfe_options_db):
    with using_request(route("铜 IV", "2026-05-01T14:59:59+08:00")):
        with pytest.raises(ValueError):
            load_option_chain_snapshot("CU", D, as_of="20260502")
    change(
        shfe_options_db, "insert into futures_daily select * from futures_daily where ts_code='CU2606.SHF'"
    )
    with pytest.raises(ValueError):
        load_option_chain_snapshot("CU2606.SHF", D)
    assert _stamp("2026-05-01T15:00:00.001+08:00") > "2026-05-01T15:00:00+08:00"


def test_no_missing_calendar_or_day_substitution(shfe_options_db):
    change(shfe_options_db, "delete from trade_calendar where cal_date='20260508'")
    with pytest.raises(ValueError, match="calendar"):
        analyze_option_chain("CU", D)


def test_forward_shocks_in_sessions(shfe_options_db):
    m = build_option_strategy_scenarios(
        "CU",
        strategy_type="bull_call_spread",
        trade_date=D,
        expiry="20260625",
        price_shocks=[0.0],
        iv_shocks=[0.0],
        days_forward=[0, 1, 100],
    )
    first, second, last = m["scenarios"]
    assert first["time_to_expiry"] - second["time_to_expiry"] == pytest.approx(1 / 252, abs=1e-8)
    assert last["time_to_expiry"] == 0


def test_settle_is_paired_and_mid_needs_aligned_pair(shfe_options_db):
    s = load_option_chain_snapshot("CU2606.SHF", D)
    call = next(q for q in s.options if q.call_put == "C" and q.strike == 80000)
    put = next(q for q in s.options if q.call_put == "P" and q.strike == 80000)
    leg = [dict(ts_code=call.ts_code, lots=1)]
    stale = "2026-05-01T05:00:00+08:00"
    end = "2026-05-01T15:00:00+08:00"
    c = replace(call, bid=2400, ask=2500, book_at=stale)
    p = replace(put, bid=1900, ask=2000, book_at=stale)
    assert marks_for_day(replace(s, options=[c, p]), leg, 0.015)[1] == "close"
    valid = replace(s, options=[replace(c, book_at=end), replace(p, book_at=end)])
    assert marks_for_day(valid, leg, 0.015)[1] == "mid"
    paired = replace(s, options=[replace(c, close=None), p])
    f, basis, _, _ = marks_for_day(paired, leg, 0.015)
    assert basis == "settle" and f == 80400
    with pytest.raises(ValueError):
        marks_for_day(replace(s, options=[replace(call, close=None, futures_settle=None)]), leg, 0.015)


def test_missing_middle_day_never_skipped(shfe_options_db):
    _insert_review_day(shfe_options_db)
    _insert_second_review_day(shfe_options_db)
    change(shfe_options_db, "update trade_calendar set is_open=1 where cal_date='20260507'")
    with pytest.raises(ValueError):
        build_option_strategy_replay("CU", "bull_call_spread", D, ["20260511"], expiry="20260625", lots=10)


def test_sparse_review_still_rehedges_and_flatten_costs(shfe_options_db):
    _insert_review_day(shfe_options_db)
    _insert_second_review_day(shfe_options_db)

    def calc(scale):
        return build_option_strategy_replay(
            "CU",
            "bull_call_spread",
            D,
            ["20260511"],
            expiry="20260625",
            lots=10,
            costs=Costs(2, 10, scale=scale),
        )

    p = calc(1)
    l = p["hedged_ledger"]
    days = l["days"]
    assert len(days) == 3 and len(p["marks"]) == 1
    assert days[0]["hedge_lots"] != 0 and days[-1]["hedge_lots"] == 0 and days[-1]["closed"]
    for a, b in zip(days, days[1:]):
        assert abs(a["residual_delta_lots"]) <= 0.5
        assert b["futures_pnl"] == pytest.approx(5 * a["hedge_lots"] * (b["forward"] - a["forward"]))
        assert sum(b["attribution"].values()) == pytest.approx(b["pnl"])
    assert l["net_cny"] == pytest.approx(sum(l["attribution_cny"].values()))
    assert l["cost_cny"] > 0 and calc(0)["summary"]["final_pnl_cash"] == pytest.approx(
        l["net_cny"] + l["cost_cny"]
    )
    assert p["performance_summary"]["win_rate"] is None


def test_prior_price_excludes_later_annual_revision(market):
    market.execute("update raw_daily set trade_date='20261215'")
    market.execute("update raw_daily_basic set trade_date='20261215'")
    market.execute(
        "insert into raw_income values('600183.SH','1','20261216','20261216','20251231','1',900,80,400,100,'2026-12-17T08:30:00+08:00')"
    )
    market.commit()
    p = research("生益科技", "2026-12-17T12:00:00+08:00", trade_date="20261216")
    assert p["status"] == "LIMITED" and p["data"]["valuation"]["pe_from_statements"] == pytest.approx(20)
    assert max(x[2] for x in p["data"]["statement_versions"]["rows"]) <= "20261215"


def test_pit_training_gate_and_inspection(market, tmp_path):
    market.execute("alter table raw_daily add column pre_close real")
    market.execute("update raw_daily set pre_close=19")
    market.execute("insert into raw_daily values('600183.SH','20261215',19,'2026-12-15T14:59:00+08:00',18)")
    market.commit()
    p = research("生益科技", "2026-12-17T12:00:00+08:00", trade_date="20261216")
    check = export_panel(p, tmp_path / "check", 2)
    assert check["late_rows"] == 1 and not check["point_in_time_verified"]
    with pytest.raises(ValueError, match="PIT_WINDOW_REJECTED"):
        export_panel(p, tmp_path / "late", 2, purpose="point_in_time")
    assert not (tmp_path / "late").exists()
    market.execute(
        "update raw_daily set _ingested_at='2026-12-16T15:00:00+08:00' where trade_date='20261216'"
    )
    market.commit()
    assert export_panel(p, tmp_path / "visible", 2, purpose="point_in_time")["point_in_time_verified"]


def test_non_session_rejected(shfe_options_db):
    change(shfe_options_db, "update trade_calendar set is_open=0 where cal_date='20260501'")
    with pytest.raises(ValueError, match="not a SHFE session"):
        load_option_chain_snapshot("CU", D)


def test_reject_malformed_visible_time(shfe_options_db):
    from tradingagents.local_research.store import _stamp

    assert _stamp("2026-12-16") is None
    assert _stamp("2026-12-16T07:00:01+00:00") == "2026-12-16T15:00:01+08:00"


def test_same_contract_rv_uses_only_contiguous_observations():
    from tradingagents.local_research.commodity import matched_rv

    with closing(sqlite3.connect(":memory:")) as c:
        c.row_factory = sqlite3.Row
        c.executescript(
            "create table raw_trade_cal(exchange,cal_date,pretrade_date,is_open); create table raw_fut_daily(ts_code,trade_date,close,vol,_ingested_at);"
        )
        for code, x in [("CU2701.SHF", 100), ("CU.SHF", 400)]:
            for i, price in enumerate((x, 101, 99)):
                c.execute(
                    "insert into raw_fut_daily values(?,?,?,?,?)",
                    (code, str(20261214 + i), price, 2, "2026-12-16T20:00:00+08:00"),
                )
        for i in range(3):
            c.execute(
                "insert into raw_trade_cal values('SHFE',?,?,1)", (str(20261214 + i), str(20261213 + i))
            )
        req = route("铜 IV", "20261216")
        f = {"ts_code": "CU2701.SHF", "trade_date": "20261216", "close": 99}
        rv = matched_rv(c, req, f, 2)
        assert rv["value"] == pytest.approx(abs(math.log(101 / 100) - math.log(99 / 101)) * math.sqrt(126))
        c.execute("delete from raw_fut_daily where ts_code='CU2701.SHF' and trade_date='20261215'")
        assert matched_rv(c, req, f, 2) is None
