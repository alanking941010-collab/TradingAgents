import pytest

from tradingagents.graph.review_context import require_visible, role_cards
from tradingagents.graph.review_quality_gate import assignment
from tradingagents.graph.volatility_review import verified


def packet():
    scope = dict(
        symbols=["AG2701.SHF"], modules=["commodity"], day="20261218", as_of="2026-12-19T07:15:31+08:00"
    )

    def card(k, **v):
        return dict(
            scope=scope["symbols"][0],
            period=scope["day"],
            field=k,
            values=v,
            known_at=scope["as_of"],
            use="observation",
            source=["test"],
        )

    return dict(
        scope=scope,
        required_constraints=[],
        cards={
            "a": card("silver_fit", first=20261016, last=20261218, n=45, au=0.5, cu=0.4, both=0.6),
            "b": card("warrants", volume=1200000, change=-1),
            "c": card("silver_pmi", index=48),
            "d": card("future", close=10000),
        },
    )


def test_cite_dated_fit_and_reject_wrong_evidence():
    p = packet()
    role = "Research Manager"
    visible = role_cards(p, role)
    assert "a" in visible and "a" not in role_cards(p, "Social Analyst")
    x = assignment(p["scope"], visible, role)["silver_fit"]
    op = dict(reason=x["observation"], supports=x["refs"], falsifier="若同月联动减弱则复核")
    require_visible(op, p, role)
    for bad in [dict(op, supports=["b"]), dict(op, reason=op["reason"].replace("60.00", "80.00"))]:
        with pytest.raises(ValueError):
            require_visible(bad, p, role)
    p["cards"]["a"]["known_at"] = "2026-12-19T08:00:00+08:00"
    with pytest.raises(ValueError):
        require_visible(op, p, role)


@pytest.mark.parametrize(
    "text",
    [
        "递延代理仅一层贴水",
        "沪铜联动更强",
        "量能温和放大",
        "递延代理与期货同向",
        "夏普类解释度提升",
        "沪金单因子解释白银收益不足半数",
        "联合解释度提升到八成",
        "买权收盘亏损",
        "本卡提供席位持仓",
        "银价对沪金解释度较高",
        "仓单120万吨",
        "该合约每手1000克",
        "沪铜上涨证明工业需求回暖",
        "联动不等于因果但残差就是避险",
        "该月为主力",
        "沪银标记价可以套利，可成交",
        "递延价低于期货收盘价",
    ],
)
def test_reject_unsupported_claims(text):
    with pytest.raises(ValueError):
        require_visible(
            dict(reason=text, supports=["d"], falsifier="若价格反转再看"), packet(), "Neutral Analyst"
        )


def test_scope_and_unit():
    p = packet()
    role = "Fundamentals Analyst"
    duties = assignment(p["scope"], role_cards(p, role), role)
    o = dict(
        reason="。".join(x["observation"] for x in duties.values()),
        supports=["b", "c"],
        falsifier="若有需求数据则复核",
    )
    require_visible(o, p, role)
    with pytest.raises(ValueError):
        require_visible(dict(o, reason=str(o["reason"]) * 2), p, role)
    with pytest.raises(ValueError):
        require_visible(dict(o, reason=str(o["reason"]).replace("千克", "吨")), p, role)
    p["scope"]["modules"].append("options")
    p["cards"]["d"].update(field="month_iv", scope="AU2701.SHF")
    with pytest.raises(ValueError, match="silver contract"):
        verified(p)
