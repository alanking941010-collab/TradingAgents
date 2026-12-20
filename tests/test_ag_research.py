import math
import sqlite3
from datetime import date, timedelta

import pytest

from tradingagents.local_research.commodity import precious_spot
from tradingagents.local_research.metal_specs import precious_receipts
from tradingagents.local_research.native_review import native_scope
from tradingagents.local_research.silver_factors import background, paired, publish, regress

CUT = "2026-12-19T07:15:31+08:00"
REQ = dict(
    symbol="AG2701.SHF",
    contract="AG2701.SHF",
    product="AG",
    trade_date="20261218",
    as_of=CUT,
    modules=["commodity"],
)


def test_independent_factors_and_singular_negative():
    data = [(3 * i - 2 * (i % 5), i, i % 5) for i in range(42)]
    fit = regress(data)
    assert (
        fit["both"] == pytest.approx(1)
        and fit["beta_au"] == pytest.approx(3)
        and fit["beta_cu"] == pytest.approx(-2)
    )
    with pytest.raises(ValueError):
        regress([(i, i, i) for i in range(42)])
    assert (
        native_scope(REQ)
        and not native_scope(dict(REQ, symbol="AU2701.SHF"))
        and not native_scope(dict(REQ, relation="spread"))
    )


def test_cutoff_breaks_window_instead_of_bridging_gaps():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("create table raw_trade_cal(exchange,is_open,cal_date,pretrade_date)")
    db.execute("create table v_cst_raw_fut_daily(ts_code,trade_date,close,vol,_ingested_at_cst)")
    dates = [(date(2026, 12, 18) - timedelta(i)).strftime("%Y%m%d") for i in range(45)]
    for i, (d, prev) in enumerate(zip(dates, dates[1:])):
        db.execute("insert into raw_trade_cal values('SHFE',1,?,?)", (d, prev))
        for j, s in enumerate(["AG2701", "AU2701", "CU2701", "AU2702"], 1):
            db.execute(
                "insert into v_cst_raw_fut_daily values(?,?,?,?,?)",
                (s + ".SHF", d, 100 + math.sin(i * j), 1, CUT),
            )
    row = paired(db, REQ)
    assert row["values"]["n"] == 43 and row["legs"] == ["AG2701.SHF", "AU2701.SHF", "CU2701.SHF"]
    db.execute(
        "update v_cst_raw_fut_daily set _ingested_at_cst='2026-12-19T07:15:32+08:00' where ts_code='AU2701.SHF' and trade_date=?",
        (dates[10],),
    )
    assert paired(db, REQ) is None
    with pytest.raises(ValueError):
        publish({"silver_fit": row}, REQ["symbol"], REQ["trade_date"], "2026-12-18T16:00:00+08:00", None)
    db.close()


def test_deferred_unit_and_monthly_timing():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "create table v_cst_raw_sge_daily(trade_date,ts_code,close,vol,amount,price_avg,_ingested_at_cst)"
    )
    db.execute("insert into v_cst_raw_sge_daily values('20261218','Ag(T+D)',10,10,100000,10,?)", (CUT,))
    data = {}
    precious_spot(db, REQ, data.__setitem__)
    assert data["spot"]["value"] == 10000
    db.execute("update v_cst_raw_sge_daily set price_avg=10000,close=10000")
    precious_spot(db, REQ, data.__setitem__)
    assert data["spot"] is None
    db.execute("create table v_cst_cn_macro_series(period_date,value,series_id,source,ingested_at_cst)")
    for m in (11, 12):
        db.execute(
            "insert into v_cst_cn_macro_series values(?,50,'CN_PMI_MFG','tushare',?)", (f"2026-{m}-01", CUT)
        )
    background(db, REQ, data.__setitem__, [])
    assert data["silver_pmi"]["period"] == "20261101"
    db.close()


def test_receipt_reconciliation():
    db = sqlite3.connect(":memory:")
    db.executescript("""
    create table raw_trade_cal(cal_date, exchange, is_open);
    insert into raw_trade_cal values ('20261218','SHFE',1),('20261217','SHFE',1);
    create table v_cst_raw_fut_wsr(trade_date,exchange,symbol,warehouse,unit,fut_name,vol,vol_chg,_ingested_at,_ingested_at_cst);
    create view v_fut_wsr_dedup as select * from v_cst_raw_fut_wsr;
    insert into v_cst_raw_fut_wsr values ('20261218','SHFE','AG','库甲','千克','白银',8,1,'a','2026-12-19T04:00:00+08:00'),
     ('20261217','SHFE','AG','库甲','千克','白银',7,0,'b','2026-12-18T04:00:00+08:00');
    """)
    req = dict(trade_date="20261218", product="AG", as_of="2026-12-19T04:00:00+08:00")
    assert precious_receipts(db, req)["volume"] == 8
    assert precious_receipts(db, dict(req, as_of="2026-12-19T03:59:59+08:00")) is None
    db.execute("update v_cst_raw_fut_wsr set vol_chg=0")
    assert precious_receipts(db, req) is None
    db.close()
