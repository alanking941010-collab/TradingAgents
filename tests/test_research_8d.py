import json

import pytest

from tests.test_research_equities import AT, CODE, ETF, D, S, stock
from tests.test_research_equities import market as market
from tradingagents.local_research import research, route, using_request


def test_visible_revisions_and_prior_quarter(market):
    market.execute(
        "insert into raw_income values(?,?,?,?,?,?,?,?,?,?,?)",
        (CODE, "1", "20261101", "20261101", "20260630", "1", 300, 30, 190, 62, "2026-12-17T09:00:00+08:00"),
    )
    market.commit()
    early = stock("2026-12-17T08:59:59+08:00")["data"]["statement_trend"]
    late = stock()["data"]["statement_trend"]
    assert early["periods"][0]["quarter"]["parent_profit"]["amount"] == 35
    assert late["periods"][0]["quarter"]["parent_profit"]["amount"] == 30
    assert late["periods"][0]["ttm"]["parent_profit"] == 80
    assert not early["revisions"] and late["revisions"][0]["end"] == "20260630"
    assert late["revisions"][0]["versions"][0]["n_income_attr_p"] == 30
    assert late["periods"][1]["quarter"]["parent_profit"]["amount"] is None


def test_tied_revision_blocks_derived_values(market):
    market.execute(
        "insert into raw_income select ts_code,report_type,ann_date,f_ann_date,end_date,update_flag,revenue,90,oper_cost,n_income,_ingested_at from raw_income where end_date='20260630'"
    )
    market.commit()
    p = stock()
    assert "AMBIGUOUS_STATEMENT:income" in p["limits"]
    assert p["data"]["statement_trend"]["periods"][0]["quarter"]["parent_profit"]["amount"] is None


def holdings(market):
    market.executescript(
        "create table raw_fund_portfolio(ts_code,ann_date,end_date,symbol,mkv,_ingested_at); alter table raw_fund_nav add column net_asset real;"
    )
    for sym in ("510300.SH", "510310.SH"):
        market.execute(
            "insert into raw_fund_nav values(?,?,?,?,?,?,?)", (sym, "20260630", "20260701", 3, "0", S, 100)
        )
        for ann, code, mv in [
            ("20260720", CODE, 95),
            ("20260830", CODE, 25),
            ("20260830", CODE, 25),
            ("20260830", sym[:6] + ".SZ", 50),
            ("20261218", CODE, 600),
        ]:
            market.execute(
                "insert into raw_fund_portfolio values(?,?,?,?,?,?)", (sym, ann, "20260630", code, mv, S)
            )
    market.commit()


def test_fund_single_vintage_overlap_and_unexplained(market):
    holdings(market)
    p = research("510300.SH ETF持仓", AT, trade_date=D, compare_etf="510310.SH")
    assert p["modules"] == ["etf"]
    a = p["data"]["lookthrough"]
    assert (a["ann_date"], a["count"], a["covered_pct"], a["unexplained_pct"]) == ("20260830", 2, 75, 25)
    assert p["data"]["overlap"]["common_weight_pct"] == 25
    assert research("我的510300.SH持仓", AT, trade_date=D)["modules"] == ["portfolio"]


def test_holdings_conflict_and_no_denominator(market):
    holdings(market)
    market.execute("update raw_fund_nav set net_asset=null")
    market.commit()
    a = research("510300.SH", AT, trade_date=D)["data"]["lookthrough"]
    assert a["covered_pct"] is None
    market.execute(
        "insert into raw_fund_portfolio values(?,?,?,?,?,?)",
        ("510300.SH", "20260830", "20260630", CODE, 40, S),
    )
    market.commit()
    p = research("510300.SH", AT, trade_date=D)
    assert "HOLDINGS_CONFLICT" in p["limits"] and not p["data"].get("lookthrough")


def test_premium_vintages_and_cross_market(market):
    early = research(ETF, AT, trade_date=D)["data"]["premium_analysis"]
    assert early["close_nav_pct"] is None and early["reference_date"] == "20261215"
    assert early["cross_market"] and early["intraday"] is None
    late = research(ETF, "20261217", trade_date=D)["data"]["premium_analysis"]
    assert late["close_nav_pct"] == pytest.approx(-2.5) and not late["known_by_close"]


def test_iopv_alignment(market):
    q = dict(
        symbol=ETF,
        quote_at="2026-12-16T14:50:00+08:00",
        iopv_at="2026-12-16T14:50:00+08:00",
        observed_at="2026-12-16T14:50:01+08:00",
        bid=1.98,
        ask=2.04,
        iopv=2,
        source="test",
    )

    def snap():
        return research(ETF, AT, trade_date=D, iopv=q)["data"]["premium_analysis"]["intraday"]

    assert snap()["bid_pct"] == pytest.approx(-1) and snap()["ask_pct"] == pytest.approx(2)
    q["iopv_at"] = "2026-12-16T14:49:59+08:00"
    assert snap() is None
    q["iopv_at"] = q["quote_at"]
    q["observed_at"] = "2026-12-18T14:50:00+08:00"
    assert snap() is None


def test_public_filing_time_and_tamper(market, tmp_path, monkeypatch):
    from tradingagents.dataflows.alan_business_db import get_news
    from tradingagents.local_research.filings import archive

    monkeypatch.setenv("TRADINGAGENTS_FILINGS", str(tmp_path))
    path = archive(
        tmp_path,
        CODE,
        "20261215",
        "生益科技公告",
        "https://static.cninfo.com.cn/finalpage/2026-12-15/1234567890.PDF",
        b"%PDF-example",
        ["600183正文", "第二页内容"],
        "2026-12-17T09:00:00+08:00",
    )
    assert not stock("2026-12-17T08:59:00+08:00")["data"]["filings"]["items"]
    assert stock()["data"]["filings"]["items"][0]["pages"] == 2
    with using_request(route("生益科技公告", AT, trade_date=D)):
        assert json.loads(get_news(CODE, "20261201", D))["filings"]["items"][0]["pages"] == 2
    assert (
        "第二页内容"
        in research(CODE, AT, trade_date=D, full_text=True)["data"]["filings"]["items"][0]["text"]
    )
    (path / "document.pdf").write_bytes(b"changed")
    assert not stock()["data"]["filings"]["items"]


def test_distinct_task_and_different_holdings_period(market):
    holdings(market)
    market.execute("update raw_fund_portfolio set end_date='20260331' where ts_code='510310.SH'")
    market.commit()
    base = research("510300.SH", AT, trade_date=D)
    p = research("510300.SH", AT, trade_date=D, compare_etf="510310.SH")
    assert p["task_id"] != base["task_id"]
    assert "COMMON_HOLDINGS_PERIOD_REQUIRED" in p["limits"] and "overlap" not in p["data"]


def test_future_announcement_with_early_ingestion_is_not_known_at_close(market):
    market.execute(
        "update raw_fund_nav set ann_date='20261217',_ingested_at='2026-12-16T14:59:00+08:00' where nav_date=?",
        (D,),
    )
    market.execute(
        "update raw_fund_daily set _ingested_at='2026-12-16T15:00:00+08:00' where trade_date=?", (D,)
    )
    market.commit()
    assert research(ETF, D, trade_date=D)["data"]["premium_pct"] is None
    assert not research(ETF, AT, trade_date=D)["data"]["premium_analysis"]["known_by_close"]


def test_pdf_pages_provenance_and_no_lookahead(market, tmp_path, monkeypatch):
    from tradingagents.local_research.filings import archive

    monkeypatch.setenv("TRADINGAGENTS_FILINGS", str(tmp_path))
    url = "https://static.cninfo.com.cn/finalpage/2026-12-17/1234567890.PDF"
    archive(tmp_path, CODE, "20261217", "示例", url, b"%PDF-test", ["文本", "签字页"], S, ocr_pages=[2])
    assert not stock()["data"]["filings"]["items"]
    p = research(CODE, AT, trade_date="20261217", full_text=True)
    item = p["data"]["filings"]["items"][0]
    assert item["status"] == "OCR_UNVERIFIED" and item["ocr_pages"] == [2] and "签字页" in item["text"]
