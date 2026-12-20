import datetime as dt
import math
import sqlite3

import pytest

from tradingagents.local_research import gold_macro as gm
from tradingagents.local_research.metal_specs import gold_receipts, profile
from tradingagents.local_research.panel_ledger import ledger


def test_rank_and_common_dates():
    days = [(dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat() for i in range(42)]
    levels = {
        k: {d: 60 + math.sin((i + 1) * (j + 1)) for i, d in enumerate(days)} for j, k in enumerate(gm.SERIES)
    }
    del levels["DEXCHUS"][days[7]]
    bars = [dict(trade_date=d.replace("-", ""), close=700 + i + math.sin(i)) for i, d in enumerate(days)][
        ::-1
    ]
    vals, spans = gm.paired(bars, levels)
    assert vals["n"] == 38 and all(a > u and b > v and days[7] not in (a, b, u, v) for a, b, u, v in spans)
    assert 0 <= vals["same_r2"] <= 1 and vals["prior_adj"] <= vals["prior_r2"]
    with pytest.raises(ValueError):
        gm.fit([[x, x] for x in range(21)], list(range(21)))
    with pytest.raises(ValueError):
        gm.paired(bars, {})


def test_cot_cutoff_and_mixed_sources():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute(
        "create table v_cst_cftc_cot(report_date,market,report_type,source,noncommercial_long,noncommercial_short,open_interest,ingested_at_cst)"
    )
    for d, t in [("2026-12-15", "15"), ("2026-12-16", "19"), ("2026-12-20", "14")]:
        db.execute(
            "insert into v_cst_cftc_cot values (?,?,?,?,?,?,?,?)",
            (
                d,
                "gold",
                "disaggregated_futures_only",
                "cftc_disagg_hist",
                33,
                16,
                55,
                "2026-12-" + t + "T17:00:00+08:00",
            ),
        )
    req = dict(trade_date="20261218", as_of="2026-12-19T07:15:31+08:00")
    row = gm.market(db, req, "gold_cot", "AU2701.SHF")
    db.close()
    assert row["period"] == "20261215" and row["values"]["net_lots"] == 17
    with pytest.raises(ValueError):
        gm.publish({"gold_cot": row}, "AU2701.SHF", "20261214", req["as_of"], lambda *args: None)


def test_receipt_reconciliation():
    db = sqlite3.connect(":memory:")
    db.executescript("""
    create table raw_trade_cal(cal_date, exchange, is_open);
    insert into raw_trade_cal values ('20261218','SHFE',1),('20261217','SHFE',1);
    create table v_cst_raw_fut_wsr(trade_date,exchange,symbol,warehouse,unit,fut_name,vol,vol_chg,_ingested_at,_ingested_at_cst);
    create view v_fut_wsr_dedup as select * from v_cst_raw_fut_wsr;
    insert into v_cst_raw_fut_wsr values ('20261218','SHFE','AU','库甲','千克','黄金',8,1,'a','2026-12-19T04:00:00+08:00'),
     ('20261217','SHFE','AU','库甲','千克','黄金',7,0,'b','2026-12-18T04:00:00+08:00');
    """)
    req = dict(trade_date="20261218", product="AU", as_of="2026-12-19T04:00:00+08:00")
    assert gold_receipts(db, req)["volume"] == 8
    assert gold_receipts(db, dict(req, as_of="2026-12-19T03:59:59+08:00")) is None
    db.execute("update v_cst_raw_fut_wsr set vol_chg=0")
    assert gold_receipts(db, req) is None
    db.close()


@pytest.mark.parametrize("basis", ["close", "settle"])
def test_gold_ledger_uses_grams_and_separate_marks(basis):
    at = "2026-12-19T05:00:00+08:00"
    days = [
        dict(trade_date=f"202612{d:02}", ts_code="AU2701.SHF", close=800, settle=800, vol=1, known_at=at)
        for d in (11, 14, 15, 16, 17, 18)
    ]
    quotes = [
        dict(
            day=x["trade_date"],
            q_at=at,
            c_at=at,
            repair=None,
            symbol="AU2701",
            code="AU2701" + side + "800.SHF",
            expiry="20261225",
            mult=1000,
            side=side,
            k=800,
            vol=5,
            close=10 + i,
            settle=16 - i,
        )
        for i, x in enumerate(days)
        for side in "CP"
    ]

    def calculate():
        return ledger(days, quotes, "20261225", 5, at, "AU2701", basis)[0]

    x = calculate()
    assert x["grams_per_lot"] == 1000 and "tonnes_per_lot" not in x
    assert x["option"] == (100000 if basis == "close" else -100000)
    assert x["fees"] == 600 + 75 * x["turnover"] and x["hedge_5"] == 0
    assert x["buyer_net"] + x["seller_net"] == -2 * x["fees"]
    quotes[0]["mult"] = 5
    with pytest.raises(ValueError):
        calculate()
    assert profile("AG2701").multiplier == 15
    assert profile("AL2701").multiplier == 5
    with pytest.raises(ValueError):
        profile("ZN2701")
