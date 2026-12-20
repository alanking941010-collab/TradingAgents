import pytest

from tradingagents.graph.review_context import require_visible, role_cards
from tradingagents.graph.review_quality_gate import assignment
from tradingagents.graph.volatility_review import verified


def packet():
    scope = dict(
        symbols=["AL2701.SHF"], modules=["commodity"], day="20261218", as_of="2026-12-19T07:15:31+08:00"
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
            "a": card("al_inputs", al_close=20000, ao_close=3000, delivery=2701),
            "b": card("warrants", volume=4000, change=-2),
            "c": card("al_social", value=11000, change=100),
            "d": card("future", close=20000),
            "e": card("weekly_stock", stock=9000),
        },
    )


def test_required_role_refs():
    p = packet()
    role = "Research Manager"
    v = role_cards(p, role)
    assert "a" in v and "a" not in role_cards(p, "News Analyst")
    d = assignment(p["scope"], v, role)["al_cost"]
    op = dict(reason=d["observation"], supports=d["refs"], falsifier="若取得完整生产成本则重估")
    require_visible(op, p, role)
    for broken in (dict(op, supports=["b"]), dict(op, reason=op["reason"] * 2)):
        with pytest.raises(ValueError):
            require_visible(broken, p, role)
    p["cards"]["a"]["values"]["delivery"] = 2702
    with pytest.raises(ValueError):
        require_visible(op, p, role)
    p["cards"]["a"]["values"]["delivery"] = 2701
    p["cards"]["a"]["known_at"] = "2026-12-20T00:00:00+08:00"
    with pytest.raises(ValueError):
        require_visible(op, p, role)


@pytest.mark.parametrize(
    "claim",
    [
        "扣除两项后的余额就是实际冶炼利润",
        "社会库存与仓单相加",
        "仓单等于社会库存",
        "PMI证明国内需求回升",
        "出口证明消费增长",
        "电价情景确认铝厂盈利",
        "利润情景不能当实测，但余额即为利润",
        "该月为主力",
        "隐含波动已快速回落",
        "前瞻波动率持续走低",
        "末端补一句成本不全",
        "铝仓单4000千克",
        "回放可成交",
    ],
)
def test_reject_unsupported_claims(claim):
    p = packet()
    with pytest.raises(ValueError, match="numeric aluminum"):
        require_visible(
            dict(reason=claim, supports=["d"], falsifier="若数据更新则重估"), p, "Neutral Analyst"
        )


def test_inventory_roles_and_foreign_iv():
    p = packet()
    role = "Fundamentals Analyst"
    duties = assignment(p["scope"], role_cards(p, role), role)
    assert set(duties["al_social"]["refs"]) == {"c", "e"}
    msg = "。".join(x["observation"] for x in duties.values())
    op = dict(reason=msg, supports=["b", "c", "e"], falsifier="若取得国内订单数据则重估")
    require_visible(op, p, role)
    with pytest.raises(ValueError):
        require_visible(dict(op, reason=msg.replace("吨", "千克")), p, role)
    p["scope"]["modules"].append("options")
    p["cards"]["d"].update(field="month_iv", scope="AO2701.SHF")
    with pytest.raises(ValueError, match="aluminum contract"):
        verified(p)
