"""Phase 4A: no live credentials, model or warehouse needed."""

import sqlite3

import pytest

from tradingagents.local_research import render_brief, research, route, using_request

DAY = "2026-12-16"
CASES = [
    ("铜库存下降，未来价格怎么看？", "CU", ["commodity"]),
    ("铜当前 IV 是否偏贵？", "CU", ["commodity", "options"]),
    ("生益科技目前估值是否合理？", "600183.SH", ["equity"]),
    ("中韩半导体 ETF 当前溢价多少？", "513310.SH", ["etf"]),
    ("我的股票持仓是否过度集中于 AI 硬件？", "PORTFOLIO", ["portfolio"]),
    ("用 ETF 期权保护持仓是否划算？", "PORTFOLIO", ["portfolio", "options"]),
]


@pytest.mark.parametrize("q,code,modules", CASES)
def test_routes(q, code, modules):
    r = route(q, DAY)
    assert r["symbol"] == code and r["modules"] == modules


@pytest.fixture
def stores(tmp_path, monkeypatch):
    def make(name, ddl):
        p = tmp_path / name
        db = sqlite3.connect(p)
        try:
            db.executescript(ddl)
            db.commit()
        finally:
            db.close()
        monkeypatch.setenv("TRADINGAGENTS_" + name + "_DB", str(p))
        return p

    ts = make(
        "TUSHARE",
        """
    create table raw_daily(ts_code,trade_date,close,_ingested_at);
    insert into raw_daily values('600183.SH','20261215',50,'2026-12-15T16:30:00');
    create table raw_daily_basic(ts_code,trade_date,close,pe_ttm,pb,_ingested_at);
    insert into raw_daily_basic values('600183.SH','20261215',50,22,3,'2026-12-15T16:31:00');
    create table raw_income(ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,revenue,n_income_attr_p,_ingested_at);
    insert into raw_income values('600183.SH','1','20261030','20261030','20260930','0',100,30,'2026-11-01T20:00:00'),('600183.SH','1','20261030','20261218','20260930','1',999,88,'2026-12-16T12:00:00'),('600183.SH','1','20261030','20261030','20260930','1',888,66,'2026-12-20T12:00:00');
    create table raw_balancesheet(ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,total_assets,total_liab,_ingested_at);
    insert into raw_balancesheet values('600183.SH','1','20261030',NULL,'20260930','0',300,200,'2026-11-01T20:00:00');
    create table raw_cashflow(ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,n_cashflow_act,_ingested_at);
    insert into raw_cashflow values('600183.SH','1','20261030',NULL,'20260930','0',23,'2026-11-01T20:00:00');
    create table raw_fund_daily(ts_code,trade_date,close,_ingested_at);
    insert into raw_fund_daily values('513310.SH','20261216',3.6,'2026-12-16T16:00:00');
    create table raw_fund_nav(ts_code,nav_date,ann_date,unit_nav,update_flag,_ingested_at);
    insert into raw_fund_nav values('513310.SH','20261215','20261215',3,'0','2026-12-16T09:00:00'),('513310.SH','20261216','20261216',3.5,'1','2026-12-17T18:00:00');
    create table raw_fut_mapping(ts_code,trade_date,mapping_ts_code,_ingested_at);
    insert into raw_fut_mapping values('CU.SHF','20261216','CU2701.SHF','2026-12-16T15:00:00');
    create table raw_fut_daily(ts_code,trade_date,close,settle,oi,vol,_ingested_at);
    insert into raw_fut_daily values('CU2701.SHF','20261216',80,79,15,30,'2026-12-16T15:03:00'),('CU2702.SHF','20261216',90,89,21,36,'2026-12-16T15:03:00');
    """,
    )
    me = make(
        "METALS",
        """create table v_cst_shfe_weekly_stock(report_date,exchange,symbol,row_kind,stock,stock_chg,unit,ingested_at_cst);
    insert into v_cst_shfe_weekly_stock values('2026-12-11','SHFE','CU','total',3000,100,'吨','2026-12-11T18:00:00+08:00'),('2026-12-16','SHFE','CU','total',8000,5000,'吨','2026-12-17T00:00:00+08:00');""",
    )
    op = make(
        "SHFE_OPTIONS",
        """create table v_cst_iv_rv_spread(trade_date,metal,underlying_symbol,term_trading_days,forward,atm_iv,atm_volume,rv_term,rv_cc_20d,annualization,term_validity,calc_at_cst);
    insert into v_cst_iv_rv_spread values('20261216','CU','CU2701',18,80,0.20,60,0.21,0.23,252,'ok','2026-12-16T19:30:00+08:00');""",
    )
    return ts, me, op


def test_no_label_or_revision_from_future(stores):
    p = research(CASES[2][0], DAY)
    a = p["data"]["income"]
    assert a["revenue"] == 100 and a["released"] == "20261030"
    assert p["data"]["balancesheet"]["total_assets"] == 300 and p["data"]["cashflow"]["n_cashflow_act"] == 23
    assert p["data"]["valuation"]["pe_ttm"] == 22 and "inventory" not in p["data"]
    assert not research("生益科技", "2026-09-30")["data"].get("income")


def test_nav_requires_identical_trade_day_and_visible_publication(stores):
    q = CASES[3][0]
    p = research(q, DAY)
    assert p["data"]["premium_pct"] is None and "NAV" in str(p["limits"])
    assert not research(q, "2026-12-16T15:30:00+08:00")["data"].get("price")
    assert research(q, "2026-12-17T20:00:00+08:00", trade_date=DAY)["data"]["premium_pct"] == pytest.approx(
        (3.6 / 3.5 - 1) * 100
    )


def test_stock_legacy_route(stores):
    from tradingagents.dataflows.interface import route_to_vendor

    for fn, k in [
        ("get_income_statement", "revenue"),
        ("get_cashflow", "n_cashflow_act"),
        ("get_balance_sheet", "total_assets"),
    ]:
        out = route_to_vendor(fn, "600183.SH", curr_date=DAY)
        assert k in out and "inventory" not in out.lower() and "999" not in out and "888" not in out
        assert "AS_OF_REQUIRED" in route_to_vendor(fn, "600183.SH")


def test_commodity_is_independent_of_option_db(stores, monkeypatch):
    monkeypatch.setenv("TRADINGAGENTS_SHFE_OPTIONS_DB", str(stores[2]) + "-missing")
    p = research(CASES[0][0], DAY)
    assert p["data"]["weekly_stock"]["stock"] == 3000 and p["data"]["future"]["close"] == 80
    assert (
        "options" not in p["modules"]
        and "volatility" not in p["data"]
        and "SHFE_OPTIONS" not in str(p["sources"])
    )
    assert research("CU2702.SHF 价格", DAY)["data"]["future"]["close"] == 90
    assert research("CU2702.SHF IV", DAY)["status"] == "LIMITED"
    assert not stores[2].with_name("SHFE_OPTIONS-missing").exists()


def test_iv_time_and_maturity(stores):
    assert not research("沪铜 IV", "2026-12-16T19:00:00+08:00")["data"].get("volatility")
    v = research("铜的波动率", DAY)["data"]["volatility"]
    assert v["atm_iv"] == 0.2 and v["annualization"] == 252
    assert not research("CU2702.SHF IV", DAY)["data"].get("volatility")


def test_portfolio_no_guess(stores):
    for q, *_ in CASES[-2:]:
        p = research(q, DAY)
        assert p["status"] == "NEEDS_INPUT" and not p["data"] and not p["sources"]
        with pytest.raises(ValueError):
            render_brief(p)


def test_explicit_input_validation(stores):
    with pytest.raises(ValueError):
        route("铜", DAY, trade_date="20261217")
    with pytest.raises(ValueError):
        route("生益科技", DAY, symbol="600183.SH;drop table x")
    with pytest.raises(ValueError):
        route("铜", "2026-12-16T15:00")
    assert route("CU2701.SHF 只看供需，不看期权", DAY)["modules"] == ["commodity"]
    assert route("中韩半导体ETF 溢价", DAY)["symbol"] == "513310.SH"
    assert route("不明标的", DAY)["modules"] == []


def test_bindings_scope_and_reset(stores):
    from tradingagents.agents.utils.options_integration import is_options_analytics_symbol

    with using_request(route("铜供需", DAY)):
        assert not is_options_analytics_symbol("CU")
        with using_request(route("铜 IV", DAY)):
            assert is_options_analytics_symbol("CU") and not is_options_analytics_symbol("AU")
        assert not is_options_analytics_symbol("CU")


def test_graph_isolated_entry(stores):
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    graph = TradingAgentsGraph.__new__(TradingAgentsGraph)
    p = graph.research_local("铜供需", DAY)
    assert p["modules"] == ["commodity"]
    assert graph.research_local("铜 IV", DAY)["modules"] == ["commodity", "options"]
    assert graph.research_local("用ETF期权保护持仓", DAY)["status"] == "NEEDS_INPUT"


def test_roll_pair_and_newer_incomplete_data(stores):
    with sqlite3.connect(stores[0]) as db:
        db.executescript("""
        insert into raw_fut_mapping values('CU.SHF','20261217','CU2702.SHF','2026-12-17T05:00:00');
        """)
    p = research("铜库存", "2026-12-17")
    assert p["data"]["mapping"]["trade_date"] == p["data"]["future"]["trade_date"] == "20261216"
    assert p["data"]["future"]["ts_code"] == "CU2701.SHF" and p["status"] == "LIMITED"


def test_bound_tools_and_no_option_on_commodity(stores, monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.runnables import RunnableLambda

    from tradingagents.agents.analysts.market_analyst import create_market_analyst
    from tradingagents.dataflows import alan_business_db as data
    from tradingagents.dataflows.interface import route_to_vendor
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    monkeypatch.setattr(data, "_shfe_db", lambda: pytest.fail("unexpected options DB"))

    class Spy:
        def bind_tools(self, tools):
            self.names = {t.name for t in tools}
            return RunnableLambda(lambda _: AIMessage(content="probe"))

    for q, expected in [("铜库存下降", False), ("铜 IV", True)]:
        observer = Spy()
        with using_request(route(q, DAY)):
            create_market_analyst(observer)(
                {"company_of_interest": "CU", "trade_date": DAY, "messages": [HumanMessage(content=q)]}
            )
            assert ("get_option_trade_context" in observer.names) == expected
            if not expected:
                assert "get_stock_data" in observer.names
                assert "weekly_stock" in route_to_vendor("get_fundamentals", "CU", DAY)
                assert "CU2701.SHF" in route_to_vendor("get_stock_data", "CU", "2026-12-15", DAY)
    graph = TradingAgentsGraph.__new__(TradingAgentsGraph)
    packet, decision = graph.propagate("CU", DAY, question="铜库存下降")
    assert packet["research"]["modules"] == ["commodity"] and decision is None


def test_explicit_missing_account_never_becomes_hold(stores):
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    g = TradingAgentsGraph.__new__(TradingAgentsGraph)
    packet, decision = g.propagate("PORTFOLIO", DAY, question="ETF期权保护持仓")
    assert decision is None and packet["research"]["status"] == "NEEDS_INPUT"


def test_no_intraday_date_escape(stores):
    from tradingagents.dataflows.interface import route_to_vendor

    with using_request(route("生益科技", "2026-10-31T17:00:00+08:00")):
        assert '"revenue": 100' not in route_to_vendor(
            "get_income_statement", "600183.SH", curr_date="2026-12-31"
        )


def test_brief_and_local_export_limits(stores, tmp_path):
    from tradingagents.local_research import export_panel

    p = research("生益科技 私人备注示例", DAY)
    assert "私人备注" not in render_brief(p)
    with pytest.raises(ValueError):
        export_panel(research("我的持仓", DAY), tmp_path / "invalid")
    assert not (tmp_path / "invalid").exists()
    assert route("CU 持仓量增加", DAY)["modules"] == ["commodity"]
    assert route("沪铜2702期权", DAY)["symbol"] == "CU2702.SHF"
    assert route("CU2701.SHF IV", DAY)["contract"] == "CU2701.SHF"
    assert route("600183.SH 和 000001.SZ 对比", DAY)["modules"] == []


def test_4a_commodity_indicator(stores):
    from tradingagents.dataflows.alan_business_db import get_indicator

    with using_request(route("铜库存", DAY)):
        text = get_indicator("CU", "close_10_ema", DAY)
        assert "close_10_ema" in text and "2026-12-16" in text


def test_4a_unknown_timestamp_and_mislabelled_contract(stores):
    with sqlite3.connect(stores[0]) as db:
        db.execute("update raw_income set _ingested_at=NULL")
    assert not research("生益科技", DAY)["data"].get("income")
    with pytest.raises(ValueError):
        route("CU2701.SHF IV", DAY, symbol="CU2702.SHF")
    assert route("铜期货持仓量", DAY)["modules"] == ["commodity"]
    assert route("铜的历史实现波动率，不看期权", DAY)["modules"] == ["commodity"]


def test_4a_no_truncated_cst_or_later_release(stores):
    from tradingagents.dataflows.interface import route_to_vendor

    with using_request(route("生益科技", "2026-11-01T19:59:59+08:00")):
        out = route_to_vendor("get_income_statement", "600183.SH", curr_date="2026-12-01")
        assert '"revenue": 100' not in out
    with using_request(route("生益科技", "2026-11-01T20:00:00+08:00")):
        out = route_to_vendor("get_income_statement", "600183.SH", curr_date="2026-12-01")
        assert '"revenue": 100' in out


def test_4a_cutoff_rejects_empty_or_missing_chain(stores):
    with sqlite3.connect(stores[2]) as db:
        db.execute("update v_cst_iv_rv_spread set term_validity='limit_locked'")
    p = research("铜 IV", DAY)
    assert "volatility" not in p["data"] and p["status"] == "LIMITED"


def test_scoped_option_chain_stays_in_requested_asset_and_day(shfe_options_db):
    from tradingagents.options.data_loader import load_option_chain_snapshot as load

    with using_request(route("铜库存", "2026-05-01")):
        with pytest.raises(ValueError):
            load("CU", "2026-05-01")
    with using_request(route("CU2606.SHF IV", "2026-04-30")):
        with pytest.raises(ValueError):
            load("CU")
    with sqlite3.connect(shfe_options_db) as db:
        db.execute("delete from futures_daily where ts_code != 'CU.SHF'")
        assert db.execute("select count(*) from futures_daily where ts_code='CU.SHF'").fetchone()[0] > 0
    with using_request(route("CU2606.SHF IV", "2026-05-01")):
        with pytest.raises(ValueError):
            load("CU2607.SHF")
        with pytest.raises(ValueError):
            load("CU", "2026-05-02", date_mode="asof")
        with pytest.raises(ValueError):
            load("CU", "2026-05-01")  # only continuous futures price in fixture


def test_scoped_chain_uses_only_exact_futures_price_and_month(shfe_options_db):
    from tradingagents.options.data_loader import load_option_chain_snapshot as load

    with sqlite3.connect(shfe_options_db) as db:
        assert db.execute("select count(*) from futures_daily where ts_code='CU2606.SHF'").fetchone()[0] > 0
    with using_request(route("CU2606.SHF IV", "2026-05-01")):
        snapshot = load("CU")
        assert {q.underlying_symbol for q in snapshot.options} == {"CU2606"}
        assert snapshot.underlying_symbol == "CU2606.SHF"


def test_scope_enforces_explicit_business_day_and_symbol(stores):
    from tradingagents.dataflows.alan_business_db import (
        get_fundamentals,
        get_income_statement,
        get_stock_data,
    )

    with using_request(route("铜库存", DAY, trade_date="20261215")):
        assert "20261216" not in get_stock_data("CU", "2026-12-01", DAY)
        assert "CU2701.SHF" not in get_fundamentals("CU", DAY)
        assert '"revenue": 100' not in get_income_statement("600183.SH", curr_date=DAY)
    with using_request(route("铜库存", DAY)):
        assert "CU2702.SHF" not in get_stock_data("CU2702.SHF", "2026-12-01", DAY)


def test_mixed_asset_symbol_and_invalid_timestamp_fail_closed(stores):
    assert route("600183.SH 与沪铜对比", DAY)["modules"] == []
    assert route("我的组合用 ETF 期权保护", DAY)["modules"] == ["portfolio", "options"]
    with sqlite3.connect(stores[0]) as db:
        db.execute("update raw_income set _ingested_at='2026-11-01'")
    assert "income" not in research("生益科技", "2026-11-01T09:30:00+08:00")["data"]


def test_missing_skills_must_not_downgrade_needs_input(stores):
    from tradingagents.local_research.skill_bridge import enrich

    assert enrich(research("我的持仓", DAY))["status"] == "NEEDS_INPUT"


def test_4a_reject_provider_override_and_authored_external_tools(stores, monkeypatch):
    from tradingagents.dataflows import interface as routes

    def forbidden(*a, **k):
        pytest.fail("external provider must not run in local scope")

    monkeypatch.setattr(routes, "get_vendor", lambda *a: "yfinance")
    monkeypatch.setitem(routes.VENDOR_METHODS["get_fundamentals"], "yfinance", forbidden)
    with using_request(route("铜供需", DAY)):
        assert "weekly_stock" in routes.route_to_vendor("get_fundamentals", "CU", DAY)
        assert "shfe_options.db" not in routes.route_to_vendor("get_stock_data", "CU", "2026-12-01", DAY)
    with using_request(route("生益科技", DAY)):
        monkeypatch.delitem(routes.VENDOR_METHODS["get_fundamentals"], "alan_db")
        assert "LIMITED" in routes.route_to_vendor("get_fundamentals", "600183.SH", DAY)


def test_4a_leg_mismatch_suppresses_spread(stores):
    with sqlite3.connect(stores[2]) as db:
        db.executescript("""
          create table option_contracts(ts_code,underlying_symbol,metal,exercise_price);
          insert into option_contracts values('A','CU2701','CU',80),('B','CU2701','CU',80);
          create table v_cst_option_daily(ts_code,price_basis,t_basis,trade_date,iv,vol,iv_calc_at_cst);
          insert into v_cst_option_daily values('A','close','trading_days','20261216',0.2,30,'2026-12-16T18:00:00+08:00'),('B','settle','trading_days','20261216',0.2,30,'2026-12-16T18:00:00+08:00');
        """)
    p = research("铜 IV", DAY)
    assert "UNVERIFIED_IV_BASIS" in p["limits"] and "spread_term_vp" not in p["data"]["volatility"]
    with sqlite3.connect(stores[2]) as db:
        db.execute("update v_cst_option_daily set price_basis='close'")
    assert research("铜 IV", DAY)["data"]["volatility"]["legs_verified"]
    with sqlite3.connect(stores[0]) as db:
        db.execute("update raw_fut_daily set close=99")
    p = research("铜 IV", DAY)
    assert "FORWARD_CLOSE_MISMATCH" in p["limits"] and "spread_term_vp" not in p["data"]["volatility"]
