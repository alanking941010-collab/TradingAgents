import sqlite3
from contextlib import closing
import pytest
from tests.test_local_research import stores as stores
from tests.iv_inputs import populate
from tradingagents.local_research import research, route
from tradingagents.local_research.evidence import prepare

DAY = "20261216"
CUT = "2026-12-18T10:13:00+08:00"


def update(p, sql):
    with closing(sqlite3.connect(p)) as c:
        c.executescript(sql)
        c.commit()


def query(mode="auto", at=CUT):
    return research("铜 IV", at, trade_date=DAY, iv_mode=mode)


def test_updated_but_numerically_identical_is_review_only(stores):
    populate(stores[2])
    good = query("strict")
    assert good["iv_mode"] == "strict" and good["data"]["volatility"]["legs_verified"]
    update(
        stores[2],
        "update v_cst_option_daily set updated_at_cst='2026-12-17T13:00:00+08:00';update v_cst_option_contracts set updated_at_cst='2026-12-17T12:00:00+08:00'",
    )
    strict = query("strict")
    later = query()
    v = later["data"]["volatility"]
    assert v["legs_verified"] and v["atm_iv"] == pytest.approx(0.2, abs=1e-7)
    assert (
        later["iv_mode"] == "review"
        and later["vintage"]["mode"] == "retrospective"
        and v["known_at"] == "2026-12-17T13:00:00+08:00"
        and later["iv_checked_at"]
    )
    assert (
        not strict["data"]["volatility"]["legs_verified"]
        and "IV_VERSION_UNAVAILABLE:q_at" in strict["limits"]
    )
    assert "spread_term_vp" not in strict["data"]["volatility"] and later["task_id"] != strict["task_id"]
    assert later["vintage"] == query()["vintage"]
    assert not query("review", "2026-12-17T12:59:59+08:00")["data"]["volatility"]["legs_verified"]
    assert query("review", "2026-12-17T13:00:00+08:00")["data"]["volatility"]["legs_verified"]
    e = prepare("铜 IV", CUT, trade_date=DAY)
    assert any(
        x["field"] == "volatility" and x["known_at"] >= "2026-12-17T13:00:00+08:00"
        for x in e["cards"].values()
    )
    strict = prepare("铜 IV", CUT, trade_date=DAY, iv_mode="strict")
    assert not any(x["field"] == "volatility" for x in strict["cards"].values())


@pytest.mark.parametrize(
    "sql,reason",
    [
        (
            "update v_cst_option_daily set price_basis='settle' where ts_code like '%P80%'",
            "IV_PRICE_BASIS_MISMATCH",
        ),
        ("update v_cst_option_daily set t_basis='calendar_days'", "IV_TIME_BASIS_MISMATCH"),
        ("update v_cst_option_contracts set maturity_date='20261224'", "IV_EXPIRY_MISMATCH"),
        ("update v_cst_iv_rv_spread set term_trading_days=6", "IV_TERM_MISMATCH"),
        ("delete from v_cst_trade_calendar where cal_date='20261220'", "IV_CALENDAR_INCOMPLETE"),
        ("update v_cst_futures_daily set close=90", "IV_FUTURE_CLOSE_MISMATCH"),
        ("update v_cst_iv_rv_spread set atm_iv=.2001", "IV_WEIGHTED_MISMATCH"),
        ("update v_cst_option_daily set vol=20", "IV_VOLUME_MISMATCH"),
        ("update v_cst_option_daily set close=close+.01", "IV_LEG_REPRICE_MISMATCH"),
        ("update v_cst_option_contracts set underlying_symbol='CU2702'", "IV_CONTRACT_MISMATCH"),
        ("update v_cst_option_daily set iv_calc_at_cst=null", "IV_MISSING_VERSION:iv_at"),
        ("insert into v_cst_option_daily select * from v_cst_option_daily limit 1", "IV_DUPLICATE_LEG"),
        ("update v_cst_option_daily set close=-1", "IV_NON_INVERTIBLE"),
        (
            "update v_cst_option_contracts set maturity_repaired_at_cst='2026-12-19T00:00:00+08:00'",
            "IV_VERSION_UNAVAILABLE:repair",
        ),
    ],
)
def test_reject_in_both_modes(stores, sql, reason):
    populate(stores[2])
    update(stores[2], sql)
    for m in ("review", "strict"):
        p = query(m)
        v = p["data"]["volatility"]
        assert reason in p["limits"] and not v["legs_verified"] and "spread_term_vp" not in v
        assert "NO_VERIFIED_OPTION_SIGNAL" in prepare("铜 IV", CUT, trade_date=DAY, iv_mode=m)["limits"]


def test_strict_cutoff_and_scope(stores):
    populate(stores[2])
    assert "volatility" not in query("strict", "2026-12-16T15:00:00+08:00")["data"]
    assert route("铜 IV 回测", CUT, trade_date=DAY)["iv_mode"] == "strict"
    with pytest.raises(ValueError):
        query("other")
    with pytest.raises(ValueError):
        research("铜 IV 回测", CUT, trade_date=DAY, iv_mode="review")
    assert "iv_mode" not in route("铜供需", CUT, trade_date=DAY)
    assert query(at=DAY)["iv_mode"] == "strict"
    update(stores[0], "update raw_fut_daily set close=85")
    p = query()
    assert not p["data"]["volatility"]["legs_verified"] and "FORWARD_CLOSE_MISMATCH" in p["limits"]


def test_strict_rejects_same_day_refresh_after_original_calculation(stores):
    populate(stores[2])
    update(stores[2], "update v_cst_option_daily set updated_at_cst='2026-12-16T20:00:00+08:00'")
    assert not query("strict", DAY)["data"]["volatility"]["legs_verified"]
    p = query("review", DAY)
    assert p["data"]["volatility"]["legs_verified"] and p["vintage"]["mode"] == "retrospective"
    assert prepare("铜 IV", DAY, iv_mode="review")["scope"]["mode"] == "retrospective"


def test_bad_price_is_not_exported(stores):
    from tradingagents.local_research import render_brief

    populate(stores[2])
    update(stores[2], "update v_cst_option_daily set close=close+1")
    p = query()
    assert "IV_LEG_REPRICE_MISMATCH" in p["limits"] and "atm_iv" not in render_brief(p)


@pytest.mark.parametrize("symbol", ["AD", "HC", "RB", "SS"])
def test_additional_metals_no_silent_substitution(symbol, stores):
    p = research(symbol + "2701.SHF IV", CUT, trade_date=DAY)
    assert p["product"] == symbol and "options" in p["modules"] and "volatility" not in p["data"]
