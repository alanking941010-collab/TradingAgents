"""Behavioral checks for CU terminology and actual use of high-frequency evidence."""

import json
from copy import deepcopy

import pytest

from tradingagents.graph import evidence_graph as eg
from tradingagents.graph.review_context import require_visible
from tradingagents.graph.review_output import invoke_role

M = "Market Analyst"
F = "Fundamentals Analyst"
C = "Conservative Analyst"
P = "Portfolio Manager"
DAY = "20261218"
CUT = "2026-12-19T08:13:54+08:00"


def sample(prices=(104, 102, 100)):
    p: dict = dict(
        scope=dict(
            symbols=["CU2701.SHF"], modules=["commodity", "options"], day=DAY, as_of=CUT, mode="retrospective"
        ),
        packet_id="test",
        cards={},
        required_constraints=[],
        limits=["MARKS_NOT_FILLS"],
    )

    def put(i, name, values, month=1, period=DAY, source="test"):
        p["cards"][f"E{i:010x}"] = dict(
            field=name,
            scope=f"CU27{month:02}.SHF",
            period=period,
            source=[source],
            known_at=CUT,
            use="observation",
            values=values,
        )

    for i in reversed(range(len(prices))):
        put(i + 1, "curve", dict(close=prices[i], anchor_minus_close=prices[0] - prices[i]), i + 1)
    put(
        4,
        "supply_demand",
        dict(refined_balance=-30, sa_refined_balance=41),
        period="2026-09",
        source="v_cst_icsg_observations",
    )
    put(5, "month_iv", dict(term_trading_days=5, atm_iv=0.27))
    for i, n, minutes in [(6, 5, 5), (7, 5, 15), (8, 20, 5)]:
        put(
            i,
            "hf_rv",
            dict(
                observations=n,
                annualization=252,
                start=20261211 if n == 5 else 20261120,
                end=20261218,
                minutes=minutes,
                value=0.248,
                continuous=0.21,
            ),
        )
    put(
        9,
        "contract_rv",
        dict(observations=5, annualization=252, start=20261211, end=20261218, frequency_days=1, value=0.23),
    )
    put(10, "warrants", dict(volume=1))
    return p


def say(text, *ids, reverse="若样本扩大则重新核对"):
    return dict(
        reason=text,
        stance="WATCH",
        confidence=40,
        falsifier=reverse,
        supports=[f"E{i:010x}" for i in ids],
        constraints=[],
    )


@pytest.mark.parametrize(
    "prices,text,bad",
    [
        ((104, 102, 100), "近强远弱，曲线呈Contango", True),
        ((104, 102, 100), "当前为Backwardation，近高远低", False),
        ((100, 102, 104), "近低远高，现为BACK", True),
        ((100, 102, 104), "近弱远强，Contango", False),
        ((100, 100, 100), "曲线为反向市场", True),
        ((100, 100, 100), "收盘曲线平坦", False),
        ((100, 102, 99), "整条曲线为Contango", True),
        ((100, 102, 99), "全段非单调", False),
        ((104, 102, 100), "曲线不是Contango，而为Backwardation", False),
        ((104, 102, 100), "近弱远强", True),
        ((104, 102, 100), "成交量逐月递减", True),
    ],
)
def test_curve_uses_all_maturities(prices, text, bad):
    p = sample(prices)
    op = say(text, 1, 2, 3)
    if bad:
        with pytest.raises(ValueError):
            require_visible(op, p, M)
    else:
        require_visible(op, p, M)


@pytest.mark.parametrize(
    "text,bad",
    [
        ("若CU2702收盘高于CU2701（转为Back），则重审", True),
        ("若CU2701收盘跌破CU2702转为Back，则重审", True),
        ("若CU2702升过CU2701转为Contango，则重审", False),
        ("若后续转为Contango，则重审", False),
        ("若近强远弱转为近弱远强，则重审", False),
        ("若近月高于远月呈Contango则复核", True),
    ],
)
def test_conditional_spread_is_not_a_current_observation(text, bad):
    op = say("当前近高远低", 1, 2, 3, reverse=text)
    if bad:
        with pytest.raises(ValueError):
            require_visible(op, sample(), M)
    else:
        require_visible(op, sample(), M)


@pytest.mark.parametrize(
    "text,bad",
    [
        ("ICSG精炼铜平衡为-30千吨缺口（国内口径+41千吨为盈余）", True),
        ("ICSG中国季调余额为41千吨", True),
        ("全球未季调缺口30千吨，季调后盈余41千吨", False),
        ("ICSG全球季调缺口30千吨", True),
        ("ICSG全球平衡未季调-30千吨，季调+4.1万吨", False),
        ("ICSG全球季调余额+4.1千吨", True),
        ("ICSG全球非季调缺口3万吨，无法推出国内供需", False),
        ("ICSG未季调为盈余，季调后为缺口", True),
        ("ICSG全球两口径不等于国内余额", False),
    ],
)
def test_worldwide_is_not_domestic(text, bad):
    op = say(text, 4)
    if bad:
        with pytest.raises(ValueError):
            require_visible(op, sample(), P)
    else:
        require_visible(op, sample(), P)


@pytest.mark.parametrize(
    "role,op",
    [
        (M, say("当前近强远弱", 1)),
        (F, say("原始与季调存在差异", 10)),
        (C, say("仅有历史成交数据", 9)),
        (C, say("仅有历史成交数据", 6)),
        (C, say("5分钟RV可用", 6)),
        (C, say("CU2701 5日5分钟总RV24.80%、连续RV21.00%，跳空导致对冲风险", 7)),
        (C, say("CU2701 5日5分钟总RV24.80%、连续RV21.00%，跳空导致对冲风险", 8)),
        (C, say("CU2701 5日5分钟总RV21.00%、连续RV24.80%，跳空导致对冲风险", 6)),
        (C, say("CU2701 5日5分钟总RV24.80%、连续RV21.00%", 6)),
        (C, say("CU2702 5日5分钟总RV24.80%、连续RV21.00%，跳空影响对冲", 6)),
    ],
)
def test_reference_alone_is_not_use(role, op):
    with pytest.raises(ValueError):
        require_visible(op, sample(), role)


def test_good_hf_and_missing_window():
    p = sample()
    op = say("CU2701 5日5分钟总RV24.80%、连续RV21.00%，跳空让日内对冲难以覆盖全部风险。", 6)
    require_visible(op, p, C)
    p["cards"]["E0000000006"]["known_at"] = "2026-12-20T00:00:00+08:00"
    with pytest.raises(ValueError):
        require_visible(op, p, C)
    del p["cards"]["E0000000006"]
    del p["cards"]["E0000000007"]
    require_visible(say("高频缺少同窗证据，无法判断跳空风险", 9), p, C)
    assert "hf_rv" not in json.loads(eg.prompt(p, C, [])[1][1]).get("key_evidence", {})


def test_correct_terminology_does_not_replace_fundamental_comparison():
    with pytest.raises(ValueError, match="icsg support"):
        require_visible(say("ICSG全球未季调缺口30千吨，不能推出国内平衡", 4), sample(), F)
    require_visible(say("ICSG全球未季调缺口30千吨，季调盈余41千吨，无法判断国内供需", 4), sample(), F)


def test_high_frequency_citation_rechecked_after_retry_and_at_decision():
    p = sample()
    messages = eg.prompt(p, C, [])
    wire = json.loads(messages[1][1])
    need = wire["key_evidence"]["hf_rv"]
    assert need["refs"] == ["E0000000006"]
    answer = say(need["observation"] + "，跳空风险无法仅靠日内对冲覆盖。", 6)

    class Model:
        calls = 0

        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, msg):
            self.calls += 1
            return {"parsed": answer if self.calls == 2 else say("只有历史观察，缺乏盘口", 6)}

    events = []
    op, _ = invoke_role(Model(), eg.Opinion, eg.check, messages, C, p, events)
    assert [e["result"] for e in events] == ["numeric_direction", "ok"]
    turns = []
    for role in list(eg.ROLES)[4:]:
        key = json.loads(eg.prompt(p, role, [])[1][1])["allowed_supports"][0]
        turns.append(
            dict(
                role=role,
                packet_id=p["packet_id"],
                opinion=op if role == C else say("回顾样本不足，保留观察", int(key[1:], 16)),
            )
        )
    assert eg.decide(p, turns)["final_trade_decision"] == "ABSTAIN"
    forged = deepcopy(turns)
    next(t for t in forged if t["role"] == C)["opinion"]["supports"] = ["E0000000007"]
    with pytest.raises(ValueError, match="hf support"):
        eg.decide(p, forged)


def test_visible_duty_is_checked_before_invocation():
    p = sample()
    msg = eg.prompt(p, C, [])
    wire = json.loads(msg[1][1])
    wire["key_evidence"]["hf_rv"]["refs"] = ["E0000000007"]
    msg[1] = ("human", json.dumps(wire))

    class Never:
        def with_structured_output(self, *a, **kw):
            return self

        def invoke(self, msg):
            pytest.fail("tampered context was sent")

    with pytest.raises(ValueError, match="invalid role context"):
        invoke_role(Never(), eg.Opinion, eg.check, msg, C, p, [])


@pytest.mark.parametrize(
    "field,phrase,bad",
    [
        ("falsifier", "若后续CU2701收盘价跌破CU2702或仓单重回增势，则近强远弱及偏紧判断被推翻。", False),
        ("falsifier", "若近月低于远月，转为Backwardation，则重审。", True),
        ("reason", "若转为Backwardation则复核", True),
        ("reason", "当前曲线并非Backwardation", True),
        ("reason", "收盘曲线为Backwardation。若CU2701跌破CU2702，则近强远弱失效。", False),
        ("reason", "曲线为Backwardation但四个月成交量逐月走低", True),
    ],
)
def test_observed_shape_vs_rejected_hypothesis(field, phrase, bad):
    op = say("当前近高远低", 1, 2, 3)
    op[field] = phrase
    if bad:
        with pytest.raises(ValueError):
            require_visible(op, sample(), M)
    else:
        require_visible(op, sample(), M)


@pytest.mark.parametrize(
    "tail",
    [
        "跳空部分约3.8个百分点，日内对冲难以覆盖。",
        "跳空风险能由日内对冲完全消除。",
        "日内对冲可完全覆盖隔夜跳空。",
    ],
)
def test_difference_of_volatilities_is_not_jump_risk(tail):
    with pytest.raises(ValueError):
        require_visible(say("CU2701 5日5分钟总RV24.80%、连续RV21.00%，" + tail, 6), sample(), C)


def test_hf_fallback_requires_same_window_not_next_available_window():
    p = sample()
    p["cards"]["E0000000006"]["values"]["start"] = 20261121
    wire = json.loads(eg.prompt(p, C, [])[1][1])
    assert wire["key_evidence"]["hf_rv"]["refs"] == ["E0000000007"]
    require_visible(say("CU2701 5日15分钟总RV24.80%、连续RV21.00%，日内对冲难覆盖隔夜跳空", 7), p, C)
    p["cards"]["E0000000007"]["use"] = "descriptive_only"
    assert not json.loads(eg.prompt(p, C, [])[1][1]).get("key_evidence")


@pytest.mark.parametrize(
    "text",
    [
        "ICSG 2026-09全球未季调-30千吨，季调+41千吨。同期仓单增加。",
        "ICSG全球未季调与季调口径都可参考。",
        "ICSG 2026-08全球未季调-30千吨，季调+41千吨。",
    ],
)
def test_supply_is_dated_and_has_two_distinct_values(text):
    with pytest.raises(ValueError):
        require_visible(say(text, 4), sample(), F)


def test_unreferenced_hf_is_not_a_premise():
    with pytest.raises(ValueError):
        require_visible(
            say("本月收盘IV低于5日日内高频RV，不能判断方向。", 5, 9), sample(), "Aggressive Analyst"
        )


def test_cannot_pool_months_across_opposite_iv_signs():
    p = sample()
    p["cards"]["E0000000005"]["values"].update(rv_term=0.23, settle_iv=0.19)
    p["cards"]["E000000000b"] = deepcopy(p["cards"]["E0000000005"])
    p["cards"]["E000000000b"]["scope"] = "CU2702.SHF"
    with pytest.raises(ValueError):
        require_visible(say("CU2701/2702收盘与结算IV均低于同窗RV", 5, 11), p, "Bear Researcher")
