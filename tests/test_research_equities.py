"""Offline regressions for public A-share/ETF tools; no model or warehouse access."""

import json
import sqlite3
from contextlib import closing

import pytest

from tradingagents.local_research import research, route, using_request

AT = "2026-12-17T12:00:00+08:00"
D = "20261216"
CODE = "600183.SH"
ETF = "513310.SH"
S = "2026-12-17T08:00:00+08:00"


@pytest.fixture
def market(tmp_path, monkeypatch):
    dest = tmp_path / "public.db"
    monkeypatch.setenv("TRADINGAGENTS_TUSHARE_DB", str(dest))
    with closing(sqlite3.connect(dest)) as db:
        db.executescript("""
        CREATE TABLE raw_daily(ts_code,trade_date,close,_ingested_at);
        CREATE TABLE raw_daily_basic(ts_code,trade_date,close,pe_ttm,pb,total_mv,_ingested_at);
        CREATE TABLE raw_bak_basic(ts_code,trade_date,industry,_ingested_at);
        CREATE TABLE raw_income(ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,revenue,n_income_attr_p,oper_cost,n_income,_ingested_at);
        CREATE TABLE raw_cashflow(ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,n_cashflow_act,c_pay_acq_const_fiolta,_ingested_at);
        CREATE TABLE raw_balancesheet(ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,total_assets,total_liab,total_cur_assets,total_cur_liab,_ingested_at);
        CREATE TABLE raw_forecast(ts_code,ann_date,end_date,type,p_change_min,p_change_max,_ingested_at);
        CREATE TABLE raw_express(ts_code,ann_date,end_date,revenue,n_income,_ingested_at);
        CREATE TABLE raw_dividend(ts_code,ann_date,end_date,div_proc,cash_div_tax,imp_ann_date,_ingested_at);
        CREATE TABLE raw_fund_nav(ts_code,nav_date,ann_date,unit_nav,update_flag,_ingested_at);
        CREATE TABLE raw_fund_daily(ts_code,trade_date,close,_ingested_at);
        """)
        db.execute("insert into raw_daily values(?,?,?,?)", (CODE, D, 20, S))
        for code, pe, sector, known in [
            (CODE, 20, "A", S),
            ("000001.SZ", 10, "A", S),
            ("000002.SZ", 20, "A", S),
            ("000003.SZ", 30, "A", S),
            ("000004.SZ", -1, "A", S),
            ("000005.SZ", 900, "B", S),
            ("000006.SZ", 500, "A", "2026-12-18T08:00:00"),
        ]:
            db.execute("insert into raw_daily_basic values(?,?,?,?,?,?,?)", (code, D, 20, pe, 2, 0.16, S))
            db.execute("insert into raw_bak_basic values(?,?,?,?)", (code, D, sector, known))
        for end, amt in [
            ("20250630", 20),
            ("20250930", 30),
            ("20251231", 50),
            ("20260630", 25),
            ("20260930", 60),
        ]:
            key = (CODE, "1", "20261030", "20261030", end, "1")
            db.execute(
                "insert into raw_income values(?,?,?,?,?,?,?,?,?,?,?)",
                (*key, amt * 10, amt, amt * 6, amt * 2, S),
            )
            db.execute("insert into raw_cashflow values(?,?,?,?,?,?,?,?,?)", (*key, amt * 3, amt, S))
            db.execute(
                "insert into raw_balancesheet values(?,?,?,?,?,?,?,?,?,?,?)", (*key, 300, 120, 180, 90, S)
            )
        db.execute(
            "insert into raw_forecast values(?,?,?,?,?,?,?)",
            (CODE, "20261018", "20260930", "预增", 40, 55, S),
        )
        db.execute("insert into raw_express values(?,?,?,?,?,?)", (CODE, "20261217", "20260930", 200, 100, S))
        db.execute(
            "insert into raw_dividend values(?,?,?,?,?,?,?)",
            (CODE, "20261101", "20260930", "预案", 0.5, None, S),
        )
        for date, nav, px in [("20261215", 1.0, 1.1), (D, 2, 1.95)]:
            db.execute("insert into raw_fund_daily values(?,?,?,?)", (ETF, date, px, S))
            db.execute(
                "insert into raw_fund_nav values(?,?,?,?,?,?)",
                (ETF, date, date, nav, "0", S if date != D else "2026-12-17T15:00:00+08:00"),
            )
        db.commit()
        yield db


def stock(at=AT):
    return research("生益科技财报估值", at, trade_date=D)


def test_quarter_ttm_quality_and_cash(market):
    p = stock()
    d = p["data"]
    f = d["financials"]
    assert f["quarter"]["parent_profit"]["amount"] == 35
    assert f["quarter"]["parent_profit"]["yoy_pct"] == pytest.approx(250)
    assert f["ttm"]["parent_profit"] == 80 and f["ytd"]["revenue"]["yoy_pct"] == 100
    assert f["quality"]["cfo_to_consolidated_profit"] == 1.5 and f["quality"]["gross_margin"] == 0.4
    assert f["quality"]["current_ratio"] == 2 and f["quality"]["operating_cash_less_capex"] == 120
    assert d["valuation"]["pe_from_statements"] == 20
    assert all(s["known_at"] <= AT for s in p["sources"])


def test_unseen_and_ambiguous_revisions(market):
    market.execute(
        "insert into raw_income values(?,?,?,?,?,?,?,?,?,?,?)",
        (CODE, "1", "20261030", "20261030", "20260930", "1", 800, 900, 600, 100, "2026-12-18T09:00:00"),
    )
    market.commit()
    assert stock()["data"]["income"]["revenue"] == 600
    market.execute("update raw_income set _ingested_at=? where revenue=800", (S,))
    market.commit()
    p = stock()
    assert "AMBIGUOUS_STATEMENT:income" in p["limits"] and "financials" not in p["data"]


def test_future_data_missing_and_nonpositive_base(market):
    assert "income" not in stock("2026-12-17T07:59:59+08:00")["data"]
    market.execute("update raw_income set n_income_attr_p=-10 where end_date='20250930'")
    market.execute("delete from raw_cashflow where end_date='20260930'")
    market.commit()
    p = stock()
    assert "STATEMENT_PERIOD_MISMATCH" in p["limits"]
    f = p["data"]["financials"]
    assert f["ytd"]["parent_profit"]["yoy_pct"] is None and f["quality"]["cfo_to_consolidated_profit"] is None


def test_industry_ex_target_negative_late_and_tie(market):
    d = stock()["data"]["peers"]
    assert d["universe_ex_target"] == 4 and d["pe_ttm"]["n"] == 3
    assert d["pe_ttm"]["median"] == 20 and d["pe_ttm"]["rank_pct"] == 50
    market.execute("delete from raw_bak_basic where ts_code='000003.SZ'")
    market.commit()
    p = stock()
    assert "THIN_PEER_GROUP" in p["limits"] and p["data"]["peers"]["pe_ttm"]["median"] is None
    market.execute("delete from raw_bak_basic")
    market.commit()
    assert "peers" not in stock()["data"]


def test_market_mismatch_not_valued(market):
    market.execute("update raw_daily set close=42")
    market.commit()
    p = stock()
    assert "VALUATION_PRICE_MISMATCH" in p["limits"] and "valuation" not in p["data"]


def test_disclosures_respect_release_and_window(market):
    from tradingagents.dataflows.interface import route_to_vendor

    with using_request(route("生益科技公告", AT, trade_date=D)):
        a = json.loads(route_to_vendor("get_news", CODE, "2026-11-01", "2026-12-31"))
        assert a["through"] == D and len(a["items"]) == 1 and a["items"][0]["kind"] == "分红进度"
        assert "LIMITED" in route_to_vendor("get_news", "600001.SH", "2026-11-01", "2026-12-31")
        b = json.loads(route_to_vendor("get_fundamentals", CODE, "2026-12-16"))
        assert b["data"]["financials"] == stock()["data"]["financials"]
        assert (
            json.loads(route_to_vendor("get_income_statement", CODE, curr_date="2026-12-16"))["statements"][
                "income"
            ]
            == b["statements"]["income"]
        )
    assert "业绩快报" not in [x["kind"] for x in stock()["data"]["announcements"]["items"]]


def test_etf_exact_day_and_correction(market):
    p = research("中韩半导体ETF", AT, trade_date=D)
    d = p["data"]
    assert d["premium_pct"] is None
    assert d["premium_reference"]["last_matched"]["date"] == "20261215"
    assert d["premium_reference"]["last_matched"]["premium_pct"] == pytest.approx(10)
    assert research("中韩半导体ETF", "20261217", trade_date=D)["data"]["premium_pct"] == pytest.approx(-2.5)
    market.execute("insert into raw_fund_nav values(?,?,?,?,?,?)", (ETF, D, D, 0, "1", "2026-12-17T16:00:00"))
    market.commit()
    p = research("中韩半导体ETF", "20261217", trade_date=D)
    assert p["data"]["premium_pct"] is None and "INVALID_NAV_VERSION" in p["limits"]


def test_etf_conflicting_nav(market):
    market.execute(
        "insert into raw_fund_nav values(?,?,?,?,?,?)", (ETF, D, D, 3, "0", "2026-12-17T15:00:00+08:00")
    )
    market.commit()
    p = research("中韩半导体ETF", "20261217", trade_date=D)
    assert p["data"]["premium_pct"] is None and "AMBIGUOUS_PRICE_OR_NAV" in p["limits"]


def test_actual_analyst_bindings_without_external_calls(market):
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.runnables import RunnableLambda

    from tradingagents.agents.analysts.fundamentals_analyst import create_fundamentals_analyst
    from tradingagents.agents.analysts.news_analyst import create_news_analyst

    class Observer:
        def bind_tools(self, tools):
            self.names = {t.name for t in tools}

            def respond(x):
                self.text = x.to_string()
                return AIMessage(content="local probe")

            return RunnableLambda(respond)

    for sym in (CODE, ETF):
        with using_request(route("", AT, symbol=sym, trade_date=D)):
            ai = Observer()
            state = {
                "company_of_interest": sym,
                "trade_date": "2026-12-16",
                "messages": [HumanMessage(content="local probe")],
            }
            create_fundamentals_analyst(ai)(state)
            if sym == ETF:
                assert ai.names == {"get_fundamentals"} and "premium_pct" in ai.text
            else:
                assert "get_income_statement" in ai.names and "historical PEG" in ai.text
            create_news_analyst(ai)(state)
            assert ai.names == {"get_news"} and "partial local" in ai.text
