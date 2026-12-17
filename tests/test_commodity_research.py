"""Point-in-time commodity evidence and option overlay regressions."""

import json
import sqlite3
from contextlib import closing

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableLambda

from tradingagents.local_research import research, route, using_request

D = "20261216"
CUT = "2026-12-17T10:30:00+08:00"
S = "2026-12-17T05:00:00+08:00"


@pytest.fixture()
def data(tmp_path, monkeypatch):
    for name in ("TUSHARE", "METALS", "SHFE_OPTIONS"):
        monkeypatch.setenv("TRADINGAGENTS_" + name + "_DB", str(tmp_path / name))
    with closing(sqlite3.connect(tmp_path / "TUSHARE")) as db:
        db.executescript("""
        create table raw_fut_daily(ts_code,trade_date,close,settle,oi,vol,_ingested_at);
        create table raw_fut_mapping(ts_code,trade_date,mapping_ts_code,_ingested_at);
        create table raw_trade_cal(exchange,cal_date,pretrade_date,is_open);
        insert into raw_trade_cal values('SHFE','20261216','20261215',1),('SHFE','20261215','20261214',1);
        """)
        db.execute("insert into raw_fut_mapping values(?,?,?,?)", ("CU.SHF", D, "CU2701.SHF", S))
        db.executemany(
            "insert into raw_fut_daily values(?,?,?,?,?,?,?)",
            [
                ("CU2701.SHF", D, 100, 101, 1000, 500, S),
                ("CU2701.SHF", "20261215", 90, 92, 800, 300, S),
                ("CU2702.SHF", D, 95, 98, 800, 300, S),
                ("CU2703.SHF", D, 80, 80, 100, 0, S),
                ("CU2704.SHF", D, 300, 300, 100, 200, "2026-12-18T05:00:00+08:00"),
                ("CU2611.SHF", D, 900, 900, 100, 30, S),
            ],
        )
        db.commit()
    with closing(sqlite3.connect(tmp_path / "METALS")) as db:
        db.executescript("""
        create table v_cst_shfe_weekly_stock(exchange,symbol,row_kind,report_date,stock,stock_chg,unit,ingested_at_cst);
        create table v_cst_macro_market_daily(metric_key,trade_date,source,metric,value,ingested_at_cst);
        create table v_cst_icsg_observations(source,dataset,region,period_type,value_kind,unit,release_key,release_date,period_end,series_key,value,ingested_at_cst);
        create table v_cst_cn_position_rank(exchange,source,symbol,trade_date,broker,long_hld,short_hld,ingested_at_cst);
        """)
        db.executemany(
            "insert into v_cst_shfe_weekly_stock values (?,?,?,?,?,?,?,?)",
            [
                ("SHFE", "CU", "total", "2026-12-11", 1050, 50, "吨", S),
                ("SHFE", "CU", "total", "2026-12-04", 1000, 0, "吨", S),
                ("SHFE", "CU", "detail", "2026-12-11", 1050, 50, "吨", S),
            ],
        )
        db.executemany(
            "insert into v_cst_macro_market_daily values(?,?,?,?,?,?)",
            [
                ("cn_cu_spot_changjiang", "2026-12-16", "ifind_edb", "spot_price", 110, S),
                ("cn_cu_spot_changjiang", "2026-12-15", "ifind_edb", "spot_price", 200, S),
            ],
        )
        db.executemany(
            "insert into v_cst_icsg_observations values(?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "icsg_public",
                    "monthly_balance",
                    "world",
                    "month",
                    "reported",
                    "kt_cu",
                    "release",
                    "2026-11-23",
                    "2026-09",
                    k,
                    val,
                    S,
                )
                for k, val in zip(
                    (
                        "refined_production",
                        "refined_usage",
                        "refined_balance",
                        "sa_refined_balance",
                        "refined_balance_adj_bonded",
                    ),
                    (2378, 2407, -30, 41, -33),
                )
            ],
        )
        db.executemany(
            "insert into v_cst_cn_position_rank values(?,?,?,?,?,?,?,?)",
            [
                ("SHFE", "tushare_fut_holding", "CU2701", "2026-12-16", f"seat{x}", 20, 25, S)
                for x in range(20)
            ],
        )
        db.execute(
            "insert into v_cst_cn_position_rank values(?,?,?,?,?,?,?,?)",
            ("SHFE", "tushare_fut_holding", "CU2701", "2026-12-16", "合计", 400, 500, S),
        )
        db.commit()
    return tmp_path


def query(q="铜供需、持仓集中度与方向", cut=CUT):
    return research(q, cut, trade_date=D)


def update(db, sql):
    with closing(sqlite3.connect(db)) as con:
        con.execute(sql)
        con.commit()


def test_commodity_bundle_and_overlay(data, monkeypatch):
    from tradingagents.local_research import store

    original = store._connect
    opened = []

    def spy(key):
        opened.append(key)
        return original(key)

    monkeypatch.setattr(store, "_connect", spy)
    a = query()
    d = a["data"]
    assert a["modules"] == ["commodity"] and "SHFE_OPTIONS" not in opened
    assert all(x["known_at"] <= CUT for x in a["sources"])
    assert d["weekly_stock"]["computed_change"] == 50
    assert d["basis"]["legs"]["anchor"]["spot_minus_futures"] == 10
    assert [x["ts_code"] for x in d["futures_curve"]["contracts"]] == ["CU2701.SHF", "CU2702.SHF"]
    assert d["futures_curve"]["spreads"][0]["near_minus_far"] == 5
    assert d["futures_trend"]["windows"]["1"]["price_change_pct"] == pytest.approx(100 / 9)
    assert d["seat_positioning"]["net_share_pct"] == -10
    assert [
        d["supply_demand"][x] for x in ("refined_balance", "sa_refined_balance", "refined_balance_adj_bonded")
    ] == [-30, 41, -33]
    b = query("铜 IV")
    assert b["modules"] == ["commodity", "options"] and b["data"] == d and "SHFE_OPTIONS" in opened
    assert "SHFE_OPTIONS:FileNotFoundError" in b["limits"] and not (data / "SHFE_OPTIONS").exists()


def test_conflicts_and_stale_legs(data):
    update(data / "METALS", "delete from v_cst_macro_market_daily where trade_date='2026-12-16'")
    update(
        data / "TUSHARE",
        "insert into raw_fut_daily values('CU2701.SHF','20261216',111,101,1000,500,'2026-12-17T06:00:00+08:00')",
    )
    p = query()
    assert "basis" not in p["data"] and "AMBIGUOUS_FUTURES_CURVE" in p["limits"]
    assert "futures_trend" not in p["data"]
    assert "AMBIGUOUS_FUTURES_ANCHOR" in p["limits"] and "future" not in p["data"]
    p = query("CU2702.SHF IV")
    assert p["data"]["future"]["ts_code"] == "CU2702.SHF" and "volatility" not in p["data"]
    assert not query(cut="2026-12-16T23:00:00+08:00")["data"]


def test_bad_seats_and_incomplete_balance(data):
    update(data / "METALS", "delete from v_cst_cn_position_rank where broker='seat0'")
    update(data / "METALS", "delete from v_cst_icsg_observations where series_key='sa_refined_balance'")
    p = query()
    assert "SEAT_TOP20_COVERAGE_INVALID" in p["limits"] and "seat_positioning" not in p["data"]
    assert "INCOMPLETE_OR_CONFLICTING_ICSG_RELEASE" in p["limits"] and "supply_demand" not in p["data"]


def test_scoped_tools_add_options_and_keep_commodity(data):
    from tradingagents.agents.analysts.fundamentals_analyst import create_fundamentals_analyst
    from tradingagents.agents.analysts.market_analyst import create_market_analyst
    from tradingagents.dataflows.alan_business_db import get_fundamentals

    class LLM:
        def bind_tools(self, tools):
            self.names = {t.name for t in tools}
            return RunnableLambda(lambda _: AIMessage(content="probe"))

    for q, wants in [("铜期货波动率", False), ("铜期权 IV", True)]:
        scope = route(q, CUT, trade_date=D)
        with using_request(scope):
            for factory, tool in [
                (create_market_analyst, "get_stock_data"),
                (create_fundamentals_analyst, "get_fundamentals"),
            ]:
                llm = LLM()
                factory(llm)(
                    dict(
                        company_of_interest="CU", trade_date="2026-12-16", messages=[HumanMessage(content=q)]
                    )
                )
                assert (
                    tool in llm.names
                    and ("get_option_trade_context" in llm.names) == wants
                    and "get_income_statement" not in llm.names
                )
            p = json.loads(get_fundamentals("CU", "2026-12-16"))
            assert p["as_of"] == CUT and p["data"]["basis"]["trade_date"] == D
            assert "volatility" not in p["data"]
    assert route("生益科技财报", CUT)["modules"] == ["equity"]
    assert route("中韩半导体ETF折溢价", CUT)["modules"] == ["etf"]
    assert route("我的铜持仓", CUT)["modules"] == ["portfolio"]


def test_scoped_price_history_uses_a_single_delivery(data):
    from tradingagents.dataflows.alan_business_db import get_stock_data

    update(
        data / "TUSHARE",
        "insert into raw_fut_mapping values('CU.SHF','20261215','CU2702.SHF','2026-12-17T05:00:00+08:00')",
    )
    update(
        data / "TUSHARE",
        "insert into raw_fut_daily values('CU2702.SHF','20261215',20,21,800,200,'2026-12-17T05:00:00+08:00')",
    )
    with using_request(route("铜供需", CUT, trade_date=D)):
        result = get_stock_data("CU", "2026-12-15", "2026-12-16")
        assert "2026-12-15" in result and "CU2701.SHF" in result and "CU2702.SHF" not in result
        assert "LIMITED" in get_stock_data("CU", "2026-12-15", "2026-12-16T20:00:00+08:00")
        assert "UNSUPPORTED_INSTRUMENT" in get_stock_data("CU2702.SHF", "2026-12-15", "2026-12-16")
