import json
import pytest
from tradingagents.graph.evidence_graph import check, prompt
from tradingagents.local_research import evidence
from tests.test_research_equities import market as market, AT, D


def sample():
    p = evidence.prepare("生益科技盈利估值", AT, trade_date=D)
    for card in p["cards"].values():
        if card["field"] == "valuation":
            card["values"]["market_cap_cny"] = 158929710128
        if card["field"] == "financials":
            card["values"]["ttm.parent_profit"] = 7618179181.28
            card["values"]["ytd.parent_profit.amount"] = 6727389219.18
    from tradingagents.local_research.equity_review import sensitivity

    p["sensitivity"] = sensitivity(p["cards"])
    return p


def opinion(p):
    return dict(
        stance="WATCH",
        reason="利润率持续性待验证",
        falsifier="若下季毛利率回落则下调预期",
        supports=[k for k, c in p["cards"].items() if c["field"] in ("valuation", "financials")],
        constraints=p["required_constraints"],
        confidence=52,
    )


@pytest.mark.parametrize(
    "bad",
    [
        "若TTM归母利润跌破约79.5亿(PE20口径)，则应下调",
        "若滚动归母净利下滑至79.46亿元",
        "TTM归母利润已经高于79.46亿元",
        "TTM归母利润突破70亿元",
        "TTM归母净利若跌破794600万元",
        "若TTM利润跌破约7.946十亿元",
        "TTM归母利润若跌破7,946,000,000元",
        "TTM归母利润距20倍估值门槛还差9亿元",
        "TTM归母已经超过20倍PE所需门槛",
        "按18倍PE，四季度需要79.46亿元归母利润",
    ],
)
@pytest.mark.parametrize("field", ["reason", "falsifier"])
def test_direction(market, bad, field):
    p = sample()
    v = opinion(p)
    v[field] = bad
    with pytest.raises(ValueError, match="numeric"):
        check(v, p)


@pytest.mark.parametrize(
    "good",
    [
        "TTM归母净利润低于79.46亿元",
        "若TTM归母利润跌破70亿元",
        "若滚动归母利润升至79.46亿元",
        "若明年先升至90亿元再回落至80亿元",
        "按18倍PE，四季度需要21.02亿元归母利润",
        "若下一季度利润低于21.02亿元则需重新评估",
        "单季毛利率若跌至32.63%，需要重估",
    ],
)
def test_real_distinctions(market, good):
    p = sample()
    v = opinion(p)
    v["reason"] = good
    assert check(v, p)["reason"] == good


def test_prior_keeps_dissent_without_quadratic_repetition(market):
    p = sample()
    turns = [
        dict(role=name, opinion={**opinion(p), "stance": stance, "reason": ("观点内容" * 60)})
        for name, stance in [
            ("Market Analyst", "WATCH"),
            ("Bull Researcher", "POSITIVE"),
            ("Bear Researcher", "NEGATIVE"),
            ("Research Manager", "WATCH"),
            ("Trader", "WATCH"),
            ("Aggressive Analyst", "POSITIVE"),
            ("Conservative Analyst", "NEGATIVE"),
            ("Neutral Analyst", "WATCH"),
        ]
    ]
    info = json.loads(prompt(p, "Portfolio Manager", turns)[1][1])
    assert info["cards"] == p["cards"] and info["required_constraints"] == p["required_constraints"]
    assert (
        len(json.dumps(info["prior"], ensure_ascii=False)) < len(json.dumps(turns, ensure_ascii=False)) * 0.6
    )
    for name in (
        "Bear Researcher",
        "Bull Researcher",
        "Conservative Analyst",
        "Aggressive Analyst",
        "Neutral Analyst",
        "Trader",
        "Research Manager",
    ):
        assert name in str(info["prior"])


@pytest.mark.parametrize("delta,word", [(0, "equal"), (-1, "below"), (1, "above")])
def test_threshold_at_boundary(market, delta, word):
    from tradingagents.graph.review_numbers import thresholds

    p = sample()
    target = p["sensitivity"]["annual_profit_cny_at_pe_20"]
    for c in p["cards"].values():
        if c["field"] == "financials":
            c["values"]["ttm.parent_profit"] = target + delta
    record = thresholds(p)[-1]
    assert record["ttm_position"] == word and record["gap_cny"] == abs(delta)
    for phrase, valid in [("跌破", delta > 0), ("突破", delta < 0), ("等于", delta == 0)]:
        op = opinion(p)
        op["reason"] = "TTM归母利润" + phrase + "约79.46亿元（PE20口径）"
        if valid:
            assert check(op, p)
        else:
            with pytest.raises(ValueError, match="numeric"):
                check(op, p)


def test_two_periods_one_sentence_and_tampering(market):
    from tradingagents.graph.review_numbers import thresholds

    p = sample()
    op = opinion(p)
    op["reason"] = "18倍PE下全年需88.29亿元且Q4需21.02亿元"
    assert check(op, p)
    op["reason"] = "18倍PE下全年需88.29亿元且Q4需88.29亿元"
    with pytest.raises(ValueError, match="quarter"):
        check(op, p)
    p["sensitivity"]["annual_profit_cny_at_pe_20"] += 1
    with pytest.raises(ValueError, match="scenario"):
        thresholds(p)


def test_etf_reference_not_relabelled_as_today(market):
    from tests.test_research_equities import ETF

    p = evidence.prepare(ETF + " 折溢价", AT, trade_date=D)
    ref = next(c for c in p["cards"].values() if c["field"] == "premium_reference")
    assert ref["period"] == "20261215" and ref["values"]["prior_pairs"] == 1 and not p.get("sensitivity")
    assert "prior_median_pct" not in ref["values"]
    assert "NAV_SAME_DAY_REQUIRED" in str(p["limits"])


@pytest.mark.parametrize(
    "text",
    [
        "PE20下全年需归母约79.46亿，Q4需约12.19亿。",
        "按18倍PE，Q4门槛约21亿元",
        "当前TTM归母利润76.18亿，尚未达到20倍要求",
        "在20倍PE下，TTM归母利润还差3.28亿元",
        "若Q4维持第三季34.4亿，明显超过18倍所需的21.02亿",
        "收入同比高于利润增速时需谨慎",
        "若TTM归母利润未能突破79.46亿则保持观察",
    ],
)
def test_realistic_phrasing(market, text):
    p = sample()
    v = opinion(p)
    v["reason"] = text
    assert check(v, p)["reason"] == text


@pytest.mark.parametrize(
    "text",
    [
        "TTM归母利润从76.18亿跌破79.46亿",
        "滚动归母净利若跌至79.5亿元则转弱",
        "TTM利润未来下探至约79.46亿元",
        "按20倍PE，TTM归母利润还差1.21亿元",
        "18倍PE下全年需21.02亿",
    ],
)
def test_alternate_direction(market, text):
    p = sample()
    v = opinion(p)
    v["falsifier"] = text
    with pytest.raises(ValueError, match="numeric"):
        check(v, p)


@pytest.mark.parametrize(
    "close,nav,wrong,right",
    [
        (
            3.72,
            3.4154,
            "配对溢价约8.92%，按价格买入即可获得相对净值的额外折让",
            "为溢价而非折价，不能当成套利",
        ),
        (3.72, 3.4154, "按场内价格折价买净值", "若未来转为折价需重新评估"),
        (3.72, 3.4154, "目前价格低于净值", "价格高于净值，溢价成本较高"),
        (0.804, 0.8056, "当前场内为溢价交易", "当前收盘价低于净值"),
        (1, 1, "当前折价买入", "当日价格与净值相同"),
    ],
)
def test_etf_price_direction(close, nav, wrong, right):
    from tradingagents.graph.review_numbers import premium_fact

    card = dict(
        scope="513310.SH",
        field="premium_reference",
        use="observation",
        period=D,
        values={
            "last_matched.close": close,
            "last_matched.unit_nav": nav,
            "last_matched.premium_pct": 100 * (close / nav - 1),
        },
    )
    p = dict(
        scope=dict(modules=["etf"], day=D, symbols=["513310.SH"]),
        cards={"E0123456789": card},
        required_constraints=[],
    )
    op = opinion(p)
    op["supports"] = ["E0123456789"]
    op["reason"] = right
    assert check(op, p)["reason"] == right
    for field in ("reason", "falsifier"):
        with pytest.raises(ValueError, match="numeric"):
            check(dict(op, **{field: wrong}), p)
    card["period"] = "20261215"
    assert not premium_fact(p)
    card["period"] = D
    card["values"]["last_matched.premium_pct"] += 0.2
    with pytest.raises(ValueError, match="numeric"):
        premium_fact(p)


@pytest.mark.parametrize("sep", ["、", "，", "且", "及"])
def test_annual_and_quarter_amounts_share_pe_but_not_period(market, sep):
    p = sample()
    op = opinion(p)
    op["reason"] = f"按条件测算PE20下全年需归母约79.46亿{sep}Q4需约12.19亿（非预测）。"
    assert check(op, p)["reason"] == op["reason"]
    for bad in (op["reason"].replace("12.19", "79.46"), op["reason"].replace("79.46", "12.19")):
        with pytest.raises(ValueError, match="numeric"):
            check(dict(op, reason=bad), p)
