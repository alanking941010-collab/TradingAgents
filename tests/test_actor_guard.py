import pytest

from tests.test_structured_reading import fixture, good, sample, seal
from tradingagents.local_research import locked_review as core
from tradingagents.local_research import structured_reading as s

FLOW = "若基差走阔，保值盘可能转向买入虚值看涨对冲，做市商补买标的会推高隐含波动率。"


@pytest.mark.parametrize(
    "line",
    [
        FLOW,
        "若现货偏紧迫使多头在期货端卖出保值，可能压低期货报价。",
        "若资金成本改变，做市商可能卖出期货对冲风险。",
        "若风险偏好转变，跨式空头减仓可能推高报价。",
    ],
)
def test_flow_is_not_an_order(line):
    with pytest.raises(ValueError, match="action claim"):
        s.clean(line, sample(), ["basis"])
    s.clean(line, sample(), ["basis"], s.ACTORS)


@pytest.mark.parametrize(
    "line",
    [
        "保值盘可能买入看涨，建议跟随。",
        "若升水扩大，直接买入看涨。",
        "若期权偏贵，做市商可能卖出，但你应做空。",
        "保值盘可能买入看涨，卖出期货。",
        "套保盘可能加仓，然后开仓。",
        "若看到买盘，请买入虚值期权。",
        "若偏紧则做空期货。",
        "若卖方可能加仓就买跨式。",
        "保值盘可能买入看涨，接着减仓。",
        "若准备入场就跟买。",
        "若空头减仓，止损。",
        "若做市商卖出，立刻平仓。",
        "若流动性收紧，建议客户加多。",
        "做市商可能买入，卖出。",
        "做市商可能买入，立即交易。",
    ],
)
def test_imperatives_and_mixed(line):
    with pytest.raises(ValueError):
        core.actor_guard(line)


def test_both_versions_persist(tmp_path, monkeypatch):
    z = good()
    z["market"]["mechanism"] = FLOW
    monkeypatch.setattr(core, "primary", lambda *_: z)
    p = seal(fixture())
    for version, passed in [(s.VERSION, False), (s.ACTORS, True)]:
        r = s.review(p, tmp_path, version=version)
        obj = core.verify(tmp_path, r["reference"], p)
        assert obj["parts"]["market"]["ok"] is passed and obj["execution_allowed"] is False
        obj["validation_version"] = "bad"
        with pytest.raises(ValueError):
            s.verify(obj, p)
