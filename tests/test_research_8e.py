"""Credit, private portfolio and independent metal evidence."""

import pytest
from tests.test_portfolio_risk import case as case, CODES
from tests.test_commodity_research import data as data, query, update, S
from tradingagents.local_research import render_brief


def statement(obj):
    obj.pop("balance", None)
    b = obj["credit_statement"] = dict(
        date=obj["snapshot_date"],
        cash=100,
        other_assets=30,
        financing_principal=600,
        accrued_interest=12,
        other_liabilities=18,
        market_value=1000,
        total_assets=1130,
        total_liabilities=630,
        net_assets=500,
        lines={x["code"]: dict(qty=x["qty"], market_value=10 * x["qty"]) for x in obj["positions"]},
    )
    return b


def test_reconciled_stress_uses_all_liabilities_and_only_principal_for_interest(case):
    obj, _, _, run = case
    statement(obj)
    p = run("信用账户对账与风险")
    d = p["data"]
    a = d["credit_reconciliation"]
    assert (
        a["status"] == "RECONCILED"
        and a["applies_to_valuation"]
        and all(x["difference"] == 0 for x in a["checks"].values())
    )
    st = d["portfolio_risk"]["stress"]
    assert st["uniform"][0]["simple_asset_to_debt"] == pytest.approx(1080 / 630)
    assert st["rate_plus_100bp_30d_cny"] == round(600 * 0.01 * 30 / 365, 2)
    with pytest.raises(ValueError):
        render_brief(p)


@pytest.mark.parametrize(
    "k",
    [
        "cash",
        "accrued_interest",
        "net_assets",
        "total_assets",
        "market_value",
        "other_liabilities",
        "qty",
        "line",
    ],
)
def test_one_cent_or_quantity_mismatch_cannot_feed_nav(case, k):
    obj, _, _, run = case
    b = statement(obj)
    if k == "qty":
        b["lines"][CODES[0]]["qty"] += 1
    elif k == "line":
        b["lines"][CODES[0]]["market_value"] += 0.01
    else:
        b[k] += 0.01
    d = run("我的信用账户对账")["data"]
    assert d["credit_reconciliation"]["status"] == "MISMATCH" and d["valuation"]["net_assets"] is None


def test_missing_interest_and_historical_statement(case):
    obj, _, dates, run = case
    b = statement(obj)
    del b["accrued_interest"]
    assert "accrued_interest" in run("我的账户对账")["data"]["credit_reconciliation"]["missing"]
    b["accrued_interest"] = 12
    b["date"] = dates[-2]
    assert run()["status"] == "NEEDS_INPUT"
    obj["snapshot_date"] = b["date"]
    d = run()["data"]
    assert (
        d["credit_reconciliation"]["status"] == "RECONCILED"
        and not d["credit_reconciliation"]["applies_to_valuation"]
        and d["valuation"]["net_assets"] is None
    )


def seed(db):
    db.executescript("""create table raw_fund_portfolio(ts_code,ann_date,end_date,symbol,mkv,_ingested_at);
    create table raw_fund_nav(ts_code,nav_date,ann_date,net_asset,update_flag,_ingested_at);
    create table v_cst_raw_stock_basic(ts_code,list_date,industry,_ingested_at_cst);
    create table v_cst_raw_kpl_concept_cons(con_code,name,ts_code,trade_date,_ingested_at_cst);""")
    for ann, code, mv in [
        ("20260701", CODES[0], 99),
        ("20260831", CODES[0], 40),
        ("20260831", CODES[2], 30),
        ("20261218", CODES[2], 90),
    ]:
        db.execute(
            "insert into raw_fund_portfolio values(?,?,?,?,?,?)", (CODES[1], ann, "20260630", code, mv, S)
        )
    db.execute(
        "insert into raw_fund_nav values(?,?,?,?,?,?)", (CODES[1], "20260630", "20260701", 100, "1", S)
    )
    db.execute("insert into v_cst_raw_stock_basic values(?,?,?,?)", (CODES[0], "20200101", "electronics", S))
    for tag in ["X", "Y"]:
        db.execute(
            "insert into v_cst_raw_kpl_concept_cons values(?,?,?,?,?)", (CODES[0], tag, tag, "20261216", S)
        )


def test_lookthrough_conservation_and_overlapping_tags(case):
    obj, db, _, run = case
    seed(db)
    obj["security_themes"] = {CODES[2]: {"A": 0.5}}
    p = run("我的组合主题穿透")
    d = p["data"]["underlying_exposure"]
    assert d["identified_weight"] == pytest.approx(0.91) and d["unresolved_weight"] == pytest.approx(0.09)
    assert d["direct_fund_overlap"] == pytest.approx(0.21) and len(d["direct_and_fund"]) == 2
    assert d["industry"]["weights"]["electronics"] == pytest.approx(0.72) and d["allocated_themes"][
        "weights"
    ]["A"] == pytest.approx(0.815)
    assert d["overlapping_concepts"]["weights"] == pytest.approx({"X": 0.72, "Y": 0.72})
    assert sum(x["combined"] for x in d["securities"]) + d["unresolved_weight"] == pytest.approx(1)
    with pytest.raises(ValueError):
        render_brief(p)


def test_undated_or_overlevered_basket_never_scaled(case):
    obj, db, _, run = case
    assert run("我的组合穿透")["data"]["underlying_exposure"]["unresolved_weight"] == pytest.approx(0.30)
    seed(db)
    db.execute("update raw_fund_nav set net_asset=60")
    p = run("我的组合穿透")
    assert p["data"]["underlying_exposure"]["unresolved_weight"] == pytest.approx(0.30)
    obj["security_themes"] = {CODES[0]: {"A": 0.6, "B": 0.6}}
    assert run("我的组合穿透")["status"] == "NEEDS_INPUT"


def test_warrants_are_separate_and_late_component_blocks_entire_total(data):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(data / "METALS")) as db:
        db.executescript("""create table v_cn_inventory_dedup(id,exchange,symbol,inventory_date,warehouse,vol,pre_vol,vol_chg,unit);
        create table v_cst_cn_inventory(id,ingested_at_cst);
        insert into v_cn_inventory_dedup values (1,'SHFE','CU','2026-12-16','A',10,9,1,'吨'),(2,'SHFE','CU','2026-12-16','B',30,32,-2,'吨'),(3,'INE','CU','2026-12-16','X',80,70,10,'吨');
        insert into v_cst_cn_inventory values(1,'2026-12-16T18:00:00+08:00'),(2,'2026-12-16T18:00:00+08:00');""")
    d = query()["data"]
    assert d["warrants"]["volume"] == 40 and d["warrants"]["change"] == -1
    assert d["physical_coverage"]["seasonal_sign_disagreement"] and d["weekly_stock"]["computed_change"] == 50
    update(
        data / "METALS",
        "update v_cst_cn_inventory set ingested_at_cst='2026-12-18T11:00:00+08:00' where id=2",
    )
    assert "warrants" not in query()["data"]


def test_ols_does_not_splice_dates_or_use_future_levels(data):
    import sqlite3, datetime as dt
    from contextlib import closing
    from tradingagents.local_research.metal_risk import factor, fit
    from tradingagents.local_research import route

    assert fit([(1, 1)] * 25, 5) is None and fit([(i, i) for i in range(19)], 5) is None
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "create table v_cst_fred_series_daily(series_id,observation_date,value,units,ingested_at_cst)"
        )
        bars = []
        price = 100
        level = 15
        for i in range(32):
            d = dt.date(2026, 12, 16) - dt.timedelta(days=31 - i)
            level += (-1) ** i
            price *= 1 + 0.02 * (-1) ** i
            bars.insert(0, dict(close=price, trade_date=d.strftime("%Y%m%d"), source="sample", known_at=S))
            db.execute(
                "insert into v_cst_fred_series_daily values(?,?,?,?,?)",
                ("VIXCLS", str(d), level, "index", S if i != 11 else "2026-12-18T05:00:00+08:00"),
            )
        r = route("铜", "2026-12-17T10:30:00+08:00", trade_date="20261216")
        a = factor(db, r, "VIXCLS", bars)
        assert a["observation_date"] == "2026-12-15" and a["paired_sessions"] == 28
        assert a["sensitivity"]["beta_pct_per_unit"] == pytest.approx(2) and a["sensitivity"][
            "shock_effect_pct"
        ] == pytest.approx(10)
        db.execute("delete from v_cst_fred_series_daily where observation_date>'2026-12-05'")
        assert factor(db, r, "VIXCLS", bars)["sensitivity"] is None


def test_indirect_only_shared_underlying_and_stale_concept(case):
    obj, db, _, run = case
    seed(db)
    db.execute("update v_cst_raw_kpl_concept_cons set trade_date=?", ("20261215",))
    db.execute("insert into raw_fund_daily select * from raw_daily where ts_code=?", (CODES[2],))
    obj["positions"][2]["kind"] = "etf"
    db.execute(
        "insert into raw_fund_portfolio values(?,?,?,?,?,?)",
        (CODES[2], "20260820", "20260630", CODES[0], 80, S),
    )
    db.execute(
        "insert into raw_fund_nav values(?,?,?,?,?,?)", (CODES[2], "20260630", "20260701", 100, "1", S)
    )
    x = run("我的组合主题穿透")["data"]["underlying_exposure"]
    assert x["multiple_funds"] == [CODES[0]]
    assert x["securities"][0]["combined"] == pytest.approx(0.8) and x["overlapping_concepts"]["weights"] == {}


def test_statement_rejects_conflicting_legacy_date(case):
    obj, db, dates, run = case
    statement(obj)
    obj["balance"] = {"date": dates[-2], "cash": 100}
    assert run()["status"] == "NEEDS_INPUT"


def test_aluminium_dated_proxy_is_not_a_world_balance(data):
    import sqlite3
    from contextlib import closing
    from tradingagents.local_research import research

    with closing(sqlite3.connect(data / "METALS")) as db:
        db.executescript("""create table if not exists v_cst_industrial_production_monthly(metal,metric,region,source,period_end,value,unit,ingested_at_cst);
        insert into v_cst_industrial_production_monthly(metal,metric,region,source,period_end,value,unit,ingested_at_cst) values ('aluminum','primary_aluminium_production','China (Estimated)','iai_alvis_primary_aluminium_production','2026-04-30',3678,'kt','2026-12-15T18:00:00+08:00');""")
    p = research("铝供需", "2026-12-17T10:30:00+08:00", trade_date="20261216")
    d = p["data"]
    profile = d["physical_coverage"]
    assert profile["physical"] == "production_only" and profile["production_region"] == "China (Estimated)"
    assert "STALE_PRODUCTION_PERIOD" in p["limits"] and "supply_demand" not in d
