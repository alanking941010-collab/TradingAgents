import sqlite3

import pytest

from tradingagents.local_research.aluminum_chain import margin_scenarios, paired, publish, series
from tradingagents.local_research.evidence import public_request
from tradingagents.local_research.metal_specs import dated_receipts
from tradingagents.local_research.native_review import native_scope

CUT = "2026-12-19T07:15:31+08:00"
REQ = dict(
    symbol="AL2701.SHF",
    contract="AL2701.SHF",
    product="AL",
    trade_date="20261218",
    as_of=CUT,
    modules=["commodity"],
)


def test_only_undated_input_can_be_ancillary():
    req = public_request(
        "沪铝 AL2701 电力成本、氧化铝、冶炼利润、社会库存与下游需求",
        CUT,
        trade_date=REQ["trade_date"],
        symbol="AL2701",
        task="al",
        iv_mode="review",
    )
    assert req["modules"] == ["commodity"] and req["symbol"] == REQ["symbol"] and native_scope(req)
    assert not native_scope(dict(req, symbol="AO2701.SHF"))
    for q in ("AL2701 和 AO2702 冶炼成本", "沪铝 AL2701 氧化铝2702 冶炼成本", "我的账户 AL2701 冶炼电价"):
        with pytest.raises(ValueError):
            public_request(q, CUT, trade_date=REQ["trade_date"], symbol="AL2701", task="al", iv_mode="review")


def test_alumina_must_be_traded_same_day_and_month():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("create table v_cst_raw_fut_daily(ts_code,trade_date,close,vol,_ingested_at_cst)")
    anchor = dict(
        ts_code=REQ["symbol"], trade_date=REQ["trade_date"], close=20000, known_at=CUT, source="test", vol=1
    )
    for code, d in [("AO2701.SHF", "20261217"), ("AO2702.SHF", "20261218")]:
        db.execute("insert into v_cst_raw_fut_daily values(?,?,3000,10,?)", (code, d, CUT))
    assert paired(db, REQ, anchor) is None
    db.execute("insert into v_cst_raw_fut_daily values('AO2701.SHF','20261218',3000,10,?)", (CUT,))
    x = paired(db, REQ, anchor)
    assert x["values"] == dict(al_close=20000, ao_close=3000, delivery=2701)
    assert paired(db, dict(REQ, as_of="2026-12-19T07:15:30+08:00"), anchor) is None
    for bad in (
        dict(x, feed="AO2702.SHF"),
        dict(x, unit="CNY/kg"),
        dict(x, known_at="2026-12-19T07:15:32+08:00"),
    ):
        with pytest.raises(ValueError):
            publish(dict(future=anchor, al_inputs=bad), REQ["symbol"], REQ["trade_date"], CUT, None)
    db.close()


def test_power_is_a_sensitivity_not_plant_profit():
    a = margin_scenarios(20000, 3000)
    b = margin_scenarios(20000, 3100)
    assert a == {30: 10160, 40: 8810, 50: 7460} and a[40] - b[40] == 193
    with pytest.raises(ValueError):
        margin_scenarios(10000, 0)


def test_social_units_period_and_export_gap():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    create table v_cst_cn_social_inventory(inventory_date,series_id,metal,region,value,unit,source,ingested_at_cst);
    create table v_cst_cn_macro_series(period_date,series_id,source,frequency,units,value,ingested_at_cst);
    """)
    for d in ["2026-12-17", "2026-12-14"]:
        db.execute(
            "insert into v_cst_cn_social_inventory values(?,'CN_AL_SOCIAL_INVENTORY','AL','CN',555,'千克','ifind_edb',?)",
            (d, CUT),
        )
    for d in ["2026-12-01", "2026-11-01", "2026-09-01"]:
        db.execute(
            "insert into v_cst_cn_macro_series values(?,'CN_EXPORT_QTY_UNWROUGHT_AL','ifind_edb','monthly','吨',20,?)",
            (d, CUT),
        )
    result = {}
    limits = []
    series(db, REQ, result.__setitem__, limits)
    assert (
        not result.get("al_social")
        and result["al_export"]["period"] == "20261101"
        and "change" not in result["al_export"]["values"]
    )
    assert "INVALID:al_social" in limits
    db.close()


def test_receipt_reconciliation():
    db = sqlite3.connect(":memory:")
    db.executescript("""
    create table raw_trade_cal(cal_date, exchange, is_open);
    insert into raw_trade_cal values ('20261218','SHFE',1),('20261217','SHFE',1);
    create table v_cst_raw_fut_wsr(trade_date,exchange,symbol,warehouse,unit,fut_name,vol,vol_chg,_ingested_at,_ingested_at_cst);
    create view v_fut_wsr_dedup as select * from v_cst_raw_fut_wsr;
    insert into v_cst_raw_fut_wsr values ('20261218','SHFE','AL','库甲','吨','铝',8,1,'a','2026-12-19T04:00:00+08:00'),
     ('20261217','SHFE','AL','库甲','吨','铝',7,0,'b','2026-12-18T04:00:00+08:00');
    """)
    req = dict(trade_date="20261218", product="AL", as_of="2026-12-19T04:00:00+08:00")
    assert dated_receipts(db, req)["volume"] == 8
    assert dated_receipts(db, dict(req, as_of="2026-12-19T03:59:59+08:00")) is None
    db.execute("update v_cst_raw_fut_wsr set vol_chg=0")
    assert dated_receipts(db, req) is None
    db.close()
