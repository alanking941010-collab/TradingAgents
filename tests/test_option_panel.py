"""Frozen-style synthetic observations; no external services or customer inputs."""

from copy import deepcopy

import pytest

from tradingagents.graph.evidence_graph import check
from tradingagents.local_research.evidence import public_request
from tradingagents.local_research.request import route

CUT = "2026-12-19T08:13:54+08:00"
DAY = "20261218"
Q = "沪铜供需、库存、基差与期限结构如何？在开仓即对冲、每日收盘再平衡条件下，期权IV相对RV是否值得买入或卖出波动率？"


def request(text, **kw):
    return public_request(text, CUT, symbol="CU2701", trade_date=DAY, iv_mode="review", **kw)


@pytest.mark.parametrize(
    "text",
    [Q, "CU2701 期权每日Delta再平衡", "铜期权开仓即对冲每日收盘再平衡", "CU2701 跨式做Delta对冲并再平衡"],
)
def test_market(text):
    r = request(text)
    assert r["symbol"] == "CU2701.SHF" and r["modules"] == ["commodity", "options"]


@pytest.mark.parametrize(
    "text",
    [
        "我的仓位",
        "信用账户",
        "持仓集中度",
        "账户敞口",
        "组合",
        "融资负债",
        "净资产",
        "我的铜持仓",
        "我的账户和CU2702",
    ],
)
def test_private(text):
    with pytest.raises(ValueError):
        request(text + Q)
    with pytest.raises(ValueError):
        request(text + Q, intent="options")


def test_basic_route():
    assert route("组合再平衡", CUT)["modules"] == ["portfolio"]
    assert request("沪铜供需与库存")["modules"] == ["commodity"]
    with pytest.raises(ValueError):
        request("沪铜再平衡")


def packet():
    def card(field, values):
        return dict(
            field=field,
            scope="CU2701.SHF",
            period=DAY,
            known_at=CUT,
            source=["market"],
            use="observation",
            values=values,
        )

    return dict(
        scope=dict(
            symbols=["CU2701.SHF"], modules=["commodity", "options"], mode="retrospective", day=DAY, as_of=CUT
        ),
        cards={
            "E0011223344": card(
                "contract_rv",
                dict(value=0.2319, observations=5, start=20261211, end=20261218, annualization=252),
            ),
            "E2233445566": card(
                "volatility", dict(atm_iv=0.2127, term_trading_days=5, rv_term=0.2319, spread_term_vp=-1.92)
            ),
        },
        limits=[],
        required_constraints=[],
    )


def opinion():
    return dict(
        stance="WATCH",
        reason="近月升水仍需观察",
        falsifier="若价差收窄则需要复核",
        supports=["E0011223344", "E2233445566"],
        constraints=[],
        confidence=50,
    )


@pytest.mark.parametrize(
    "text",
    [
        "ATM IV 0.2127低于20日RV 0.2319约1.9点",
        "20日实现波动率为23.19%",
        "五日RV为33.11%",
        "RV20=23.19%",
        "atm_iv减rv_term由负转正并连续两日以上，则偏紧与波动低估可追踪",
        "IV−RV为正说明期权低估",
        "IV-RV小于0说明波动率偏贵",
        "RV-IV为负说明IV低估",
        "IV-RV为+1.92点",
        "5日RV高于IV，因此应当买入波动率",
    ],
)
@pytest.mark.parametrize("field", ["reason", "falsifier"])
def test_rejects_window_or_sign(text, field):
    with pytest.raises(ValueError, match="numeric"):
        check(dict(opinion(), **{field: text}), packet())


@pytest.mark.parametrize(
    "text",
    [
        "5日RV为23.19%",
        "5日RV为0.2319",
        "IV−RV为负不能直接证明低估",
        "历史波动率不能直接当成未来预测",
        "同期限IV减RV为-1.92个波动率点",
    ],
)
def test_correct(text):
    assert check(dict(opinion(), reason=text), packet())["reason"] == text


@pytest.mark.parametrize(
    "iv,rv,sign,ok,bad",
    [
        (0.25, 0.20, "above", "IV-RV为+5点", "IV低于RV"),
        (0.20, 0.25, "below", "RV-IV为5点", "IV-RV为正"),
        (0.20, 0.20, "equal", "IV-RV等于0", "RV高于IV"),
    ],
)
def test_equal_and_inverse(iv, rv, sign, ok, bad):
    from tradingagents.graph.volatility_review import verified

    p = packet()
    c = p["cards"]
    c["E0011223344"]["values"]["value"] = rv
    c["E2233445566"]["values"].update(atm_iv=iv, rv_term=rv, spread_term_vp=100 * (iv - rv))
    assert verified(p)[0]["iv_vs_past_rv"] == sign
    assert check(dict(opinion(), reason=ok), p)
    with pytest.raises(ValueError, match="numeric"):
        check(dict(opinion(), falsifier=bad), p)


def test_duplicate_close_and_distinct_settle():
    from tradingagents.graph.volatility_review import verified

    p = packet()
    q = p["cards"]["E9999999999"] = deepcopy(p["cards"]["E2233445566"])
    q["field"] = "month_iv"
    q["values"].update(settle_iv=0.30, settle_spread_vp=6.81)
    assert len(verified(p)) == 2
    assert check(dict(opinion(), reason="收盘 IV-RV 为负"), p)
    assert check(dict(opinion(), reason="结算 IV-RV 为正", supports=["E9999999999"]), p)
    with pytest.raises(ValueError):
        check(dict(opinion(), reason="结算IV-RV为负"), p)
    q["values"]["rv_term"] = 0.22
    with pytest.raises(ValueError):
        verified(p)


@pytest.mark.parametrize(
    "key,bad", [("scope", "CU2702.SHF"), ("period", "20261217"), ("known_at", "2026-12-19T08:13:55+08:00")]
)
def test_crossed_evidence(key, bad):
    from tradingagents.graph.volatility_review import verified

    p = packet()
    p["cards"]["E0011223344"][key] = bad
    with pytest.raises(ValueError):
        verified(p)


def test_warrant_product_not_warehouse_label():
    import sqlite3
    from contextlib import closing

    from tradingagents.local_research.option_panel import warrants

    with closing(sqlite3.connect(":memory:")) as c:
        c.execute(
            "create table v_fut_wsr_dedup(trade_date,warehouse,vol,vol_chg,_ingested_at,exchange,symbol,fut_name,unit)"
        )
        days = [DAY, "20261217"]
        for i, d in enumerate(days):
            for name, fut, v in [
                ("中储临港保税", "铜", 15),
                ("中储临港保税", "铜(BC)", 1000),
                ("另一仓", "铜", 7),
            ]:
                c.execute(
                    "insert into v_fut_wsr_dedup values(?,?,?,?,?,?,?,?,?)",
                    (d, name, v - i, 1, CUT, "SHFE", "CU", fut, "吨"),
                )
        assert warrants(c, days, CUT)[0] == {"volume": 22, "change": 2, "warehouses": 2}
        with pytest.raises(ValueError):
            warrants(c, days, "2026-12-19T08:13:53+08:00")
        c.execute("update v_fut_wsr_dedup set vol_chg=30 where warehouse='另一仓'")
        with pytest.raises(ValueError):
            warrants(c, days, CUT)


def test_high_freq_missing_or_inconsistent():
    import sqlite3
    from contextlib import closing

    from tradingagents.local_research.option_panel import high_frequency

    with closing(sqlite3.connect(":memory:")) as c:
        c.execute(
            "create table v_cst_contract_realized_vol(contract,freq,trade_date,sum_sq_returns,rv,rv_cont,bar_count,session_status,annualization,calc_at_cst)"
        )
        days = [DAY, "20261217", "20261216"]
        for d in days[:2]:
            c.execute(
                "insert into v_cst_contract_realized_vol values(?,?,?,?,?,?,?,?,?,?)",
                ("CU2701", "rv_5min", d, 0.04 / 252, 0.2, 0.18, 20, "complete", 252, CUT),
            )
        assert high_frequency(c, "CU2701", days, 2, 5, CUT)[0]["value"] == pytest.approx(0.2)
        with pytest.raises(ValueError):
            high_frequency(c, "CU2701", days, 2, 15, CUT)
        c.execute("update v_cst_contract_realized_vol set rv=.25")
        with pytest.raises(ValueError):
            high_frequency(c, "CU2701", days, 2, 5, CUT)


def test_role_retry_with_sign_guard():
    from tradingagents.graph.evidence_graph import Opinion, prompt
    from tradingagents.graph.review_output import invoke_role
    from tradingagents.local_research.evidence import checksum

    p = packet()
    p["packet_id"] = checksum(p)
    events = []

    class Model:
        def with_structured_output(self, *a, **kw):
            return self

        def invoke(self, messages):
            return {
                "parsed": dict(
                    opinion(), reason="IV-RV为正说明低估" if len(messages) == 2 else "同期限IV-RV为负"
                )
            }

    item, _ = invoke_role(Model(), Opinion, check, prompt(p, "Trader", []), "Trader", p, events)
    assert [x["result"] for x in events] == ["numeric_direction", "ok"] and item[
        "reason"
    ] == "同期限IV-RV为负"


@pytest.mark.parametrize(
    "bad",
    [
        "铜仓单日度减少9365张",
        "近月短窗波动仍在抬升",
        "23.19%是20日RV",
        "RV（20日）为23.19%",
        "CU2702的5日RV为23.19%",
        "5日RV为23.19点",
    ],
)
def test_wrong_units_or_uncited_windows(bad):
    with pytest.raises(ValueError, match="numeric"):
        check(dict(opinion(), reason=bad), packet())


def test_minor_units_and_multiple_fixed_months():
    from tradingagents.graph.volatility_review import verified

    p = packet()
    c = p["cards"]
    rv = c["E3123456789"] = deepcopy(c["E0011223344"])
    rv["scope"] = "CU2702.SHF"
    rv["values"].update(value=0.3445, observations=25, start=20261113)
    iv = c["E4123456789"] = deepcopy(c["E2233445566"])
    iv["scope"] = "CU2702.SHF"
    iv["values"].update(atm_iv=0.2199, term_trading_days=25, rv_term=0.3445, spread_term_vp=-12.46)
    assert len(verified(p)) == 2
    op = dict(opinion(), reason="CU2702的25日RV为34.45%，仓单减少9365吨", supports=["E3123456789"])
    assert check(op, p)
    with pytest.raises(ValueError, match="numeric"):
        check(dict(op, supports=["E0011223344"]), p)
    with pytest.raises(ValueError, match="numeric"):
        check(dict(op, reason="CU2701的25日RV为34.45%"), p)


def test_reject_stale_prices_and_ranks():
    import sqlite3
    from contextlib import closing

    from tradingagents.local_research.option_panel import seats, window

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "create table v_cst_raw_fut_holding(broker,long_hld,short_hld,_ingested_at_cst,exchange,symbol,trade_date)"
        )
        db.executemany(
            "insert into v_cst_raw_fut_holding values(?,?,?,?,?,?,?)",
            [(str(x), 10, 9, CUT, "SHFE", "CU2701", DAY) for x in range(20)],
        )
        assert seats(db, "CU2701", DAY, CUT, 300)[0]["net_lots"] == 20
        with pytest.raises(ValueError):
            seats(db, "CU2701", DAY, "2026-12-19T08:13:53+08:00", 300)
        db.execute("delete from v_cst_raw_fut_holding where broker='3'")
        with pytest.raises(ValueError):
            seats(db, "CU2701", DAY, CUT, 300)
    dates = [DAY, "20261217", "20261216"]
    bars = [
        dict(trade_date=d, close=100 + i, vol=10, ts_code="CU2701.SHF", known_at=CUT)
        for i, d in enumerate(dates)
    ]
    assert window(bars, dates, 2)[0]["observations"] == 2
    bars[1]["ts_code"] = "CU2702.SHF"
    with pytest.raises(ValueError):
        window(bars, dates, 2)


@pytest.mark.parametrize(
    "statement,valid",
    [
        ("ICSG精炼铜缺口30万吨", False),
        ("ICSG精炼铜缺口30千吨", True),
        ("ICSG精炼铜缺口3万吨", True),
        ("ICSG未季调缺口3万吨，季调后过剩4.1万吨", True),
        ("ICSG季调后短缺41千吨", False),
        ("ICSG缺口30000吨", True),
    ],
)
def test_no_factor_ten_icsg(statement, valid):
    p = packet()
    p["cards"]["E7777777777"] = dict(
        field="supply_demand",
        scope="CU2701.SHF",
        period="2026-09",
        known_at=CUT,
        source=["ICSG"],
        values=dict(refined_balance=-30, sa_refined_balance=41),
        use="observation",
    )
    op = dict(opinion(), reason=statement, supports=["E7777777777"])
    if valid:
        assert check(op, p)
    else:
        with pytest.raises(ValueError, match="numeric supply"):
            check(op, p)
