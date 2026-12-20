import json
from copy import deepcopy

import pytest

from tradingagents.graph import evidence_graph as eg
from tradingagents.graph.review_context import require_visible, restore_cards, role_cards
from tradingagents.graph.review_quality_gate import assignment, facts
from tradingagents.local_research.native_review import native_scope

CUT = "2026-12-19T07:15:31+08:00"


def macro():
    scope = dict(
        symbols=["AU2701.SHF"],
        day="20261218",
        as_of=CUT,
        modules=["commodity"],
        mode="retrospective",
        focus=[],
    )
    cards = {}
    for i, (field, v) in enumerate(
        [
            ("future", dict(close=790)),
            ("gold_fit", dict(n=36, same_r2=0.1, prior_r2=0.24)),
            ("gold_gld", dict(holdings_tonnes=1000)),
            ("gold_cot", dict(net_lots=100)),
            ("warrants", dict(volume=5000, change=0)),
        ]
    ):
        cards[f"E{i:010x}"] = dict(
            field=field,
            values=v,
            scope="AU2701.SHF",
            source=["test"],
            period="20261218",
            known_at=CUT,
            use="observation",
        )
    return dict(cards=cards, scope=scope, limits=[], required_constraints=[], packet_id="id")


def opinion(text, refs):
    return dict(
        stance="WATCH",
        reason=text,
        falsifier="若同月价格转弱则重估",
        confidence=47,
        supports=refs,
        constraints=[],
    )


def test_gold_view_and_replay():
    p = macro()
    turns: list[dict] = []
    for role in eg.ROLES:
        visible = role_cards(p, role)
        sysmsg, data = eg.prompt(p, role, [])
        wire = json.loads(data[1])
        assert restore_cards(wire) == visible
        assert "单位吨" not in sysmsg[1] and "verified_volatility" not in wire
        duties = assignment(p["scope"], visible, role)
        refs = [ref for duty in duties.values() for ref in duty["refs"]] or ["E0000000000"]
        reason = "。".join(d["observation"] for d in duties.values()) + "。市场方向证据不足。"
        op = opinion(reason, refs)
        require_visible(op, p, role)
        turns.append(dict(role=role, opinion=op, packet_id="id"))
    assert eg.decide(p, turns)["execution_allowed"] is False
    assert "E0000000001" not in role_cards(p, "Fundamentals Analyst")
    turns[-1]["opinion"]["supports"] = ["E0000000000"]
    with pytest.raises(ValueError, match="gold required"):
        eg.decide(p, turns)


@pytest.mark.parametrize(
    "text",
    [
        "ICSG精炼铜说明短缺",
        "仓单余额5000吨",
        "沪金每手5吨",
        "残差就是避险需求",
        "GLD证明避险买盘",
        "历史标记可成交",
        "同日R²50.00%",
        "仓单余额4000千克",
        "AU2701跨式买方收盘盈利",
        "可见时间就是官方发布时间",
        "回归R²仅0.05",
        "仓单表明库存无变化",
        "COMEX结算高于沪金收盘",
        "非商业净多处于高位",
    ],
)
@pytest.mark.parametrize("slot", ["reason", "falsifier"])
def test_wrong_claim_in_either_field(text, slot):
    p = macro()
    op = opinion("当前市场证据不足", ["E0000000000"])
    op[slot] = text
    with pytest.raises(ValueError, match="numeric"):
        require_visible(op, p, "Neutral Analyst")


def test_gold_curve_hf_and_native_boundary():
    p = macro()
    p["scope"]["modules"].append("options")
    for i, (field, v) in enumerate(
        [
            ("curve", dict(close=70)),
            ("curve", dict(close=71)),
            ("month_iv", dict(term_trading_days=5)),
            ("contract_rv", dict(start=20261211, end=20261218, observations=5, annualization=252)),
            (
                "hf_rv",
                dict(
                    start=20261211,
                    end=20261218,
                    observations=5,
                    annualization=252,
                    minutes=5,
                    value=0.24,
                    continuous=0.17,
                ),
            ),
        ]
    ):
        p["cards"][str(i)] = dict(
            deepcopy(p["cards"]["E0000000000"]),
            field=field,
            values=v,
            scope="AU2702.SHF" if i == 1 else "AU2701.SHF",
        )
    assert facts(p["scope"], p["cards"])["curve"]["shape"] == "Contango"
    role = "Conservative Analyst"
    h = assignment(p["scope"], role_cards(p, role), role)["hf_rv"]
    op = opinion(h["observation"] + "，日内对冲不能完全覆盖跳空风险。", h["refs"])
    require_visible(op, p, role)
    op["reason"] = op["reason"].replace("24.00", "34.00")
    with pytest.raises(ValueError, match="numeric"):
        require_visible(op, p, role)
    assert native_scope(dict(modules=["commodity"], symbol="AU2701.SHF", product="AU"))
    assert not native_scope(dict(modules=["portfolio"], symbol="AU2701.SHF", product="AU"))
    assert not native_scope(dict(modules=["commodity"], symbol="AU2701.SHF", product="AU", relation="joint"))


@pytest.mark.parametrize(
    "text",
    ["历史标记不意味着可成交", "跨式并不代表实际可成交", "VIX不代表避险需求", "不能由回归残差推断避险需求"],
)
def test_valid_gold_disclaimer(text):
    op = opinion(text, ["E0000000000"])
    require_visible(op, macro(), "Neutral Analyst")


@pytest.mark.parametrize(
    "text",
    [
        "月内仓单余额不变",
        "拟合优度未校正已为负",
        "近端涨幅高于远端",
        "沪金主力走势偏强",
        "该合约成交与持仓平稳",
        "未解释部分就是避险需求",
        "仓单表明库存不变",
        "沪金收于现货之下",
        "回放可成交",
        "历史标记不代表成交但残差就是避险需求",
    ],
)
def test_reject_unobserved_comparisons(text):
    p = macro()
    p["cards"]["E0000000005"] = dict(
        p["cards"]["E0000000000"], field="basis", values={"legs.anchor.spot_minus_futures": -0.62}
    )
    with pytest.raises(ValueError, match="numeric"):
        require_visible(opinion(text, ["E0000000000"]), p, "Neutral Analyst")


def test_frequency_direction_needs_same_window_and_own_refs():
    p = macro()
    p["scope"]["modules"].append("options")
    for i, (field, v) in enumerate(
        [
            ("month_iv", dict(term_trading_days=5, atm_iv=0.23, rv_term=0.11)),
            (
                "contract_rv",
                dict(start=20261211, end=20261218, observations=5, value=0.11, annualization=252),
            ),
            (
                "hf_rv",
                dict(
                    start=20261211,
                    end=20261218,
                    observations=5,
                    annualization=252,
                    minutes=5,
                    value=0.24,
                    continuous=0.17,
                ),
            ),
        ]
    ):
        p["cards"][str(i)] = dict(p["cards"]["E0000000000"], field=field, values=v)
    role = "Portfolio Manager"
    duty = assignment(p["scope"], p["cards"], role)["iv"]
    assert "低于同窗分钟总波动" in duty["observation"]
    op = opinion(duty["observation"], duty["refs"])
    require_visible(op, p, role)
    op["falsifier"] = "收盘隐波高于同窗分钟总波动"
    with pytest.raises(ValueError, match="frequency"):
        require_visible(op, p, role)
