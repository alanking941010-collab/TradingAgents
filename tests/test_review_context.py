"""Role views must be useful, lossless and enforced at both review gates."""

import json
from copy import deepcopy

import pytest

from tradingagents.graph import evidence_graph as graph
from tradingagents.graph.review_output import invoke_role


def packet():
    p: dict = dict(
        scope=dict(
            symbols=["CU2701.SHF"],
            modules=["commodity", "options"],
            mode="retrospective",
            day="20261218",
            as_of="2026-12-19T08:13:54+08:00",
        ),
        packet_id="panel",
        cards={},
        required_constraints=[],
        limits=["NO_SYNCHRONOUS_EXECUTION_QUOTES"],
    )
    for i, field in enumerate(
        (
            "future",
            "warrants",
            "weekly_stock",
            "spot",
            "basis",
            "supply_demand",
            "seat_positioning",
            "curve",
            "straddle_close",
            "straddle_settle",
            "hf_rv",
            "contract_rv",
            "month_iv",
            "futures_trend",
            "historical_veto",
        )
    ):
        ref = f"E{i:010x}"
        values = {"value": i}
        if field == "contract_rv":
            values = dict(value=0.23, observations=5, start=20261211, end=20261218, annualization=252)
        if field == "month_iv":
            values = dict(
                atm_iv=0.21,
                term_trading_days=5,
                rv_term=0.23,
                spread_term_vp=-2,
                settle_iv=0.25,
                settle_spread_vp=2,
            )
        if field == "hf_rv":
            values = dict(minutes=5, observations=5, value=0.21, continuous=0.20)
        if field == "historical_veto":
            p["required_constraints"].append(ref)
        p["cards"][ref] = dict(
            field=field,
            scope="CU2701.SHF",
            period="20261218",
            known_at=p["scope"]["as_of"],
            use="veto" if field == "historical_veto" else "observation",
            source=["public"],
            values=values,
        )
    return p


def wire(p, role, turns=()):
    return json.loads(graph.prompt(p, role, turns)[1][1])


def opinion(p, ref):
    return dict(
        reason="仅有同日观察数据",
        falsifier="若后续走势反向则需复核",
        confidence=40,
        stance="WATCH",
        supports=[ref],
        constraints=p["required_constraints"],
    )


@pytest.mark.parametrize(
    "role,needed,excluded",
    [
        ("Market Analyst", {"curve", "seat_positioning", "future"}, {"straddle_close"}),
        (
            "Fundamentals Analyst",
            {"supply_demand", "basis", "weekly_stock", "warrants"},
            {"hf_rv", "straddle_settle"},
        ),
        ("News Analyst", {"supply_demand"}, {"straddle_close", "hf_rv"}),
        ("Social Analyst", {"seat_positioning"}, {"month_iv", "hf_rv"}),
        ("Trader", {"straddle_close", "straddle_settle", "month_iv", "contract_rv"}, {"supply_demand"}),
        ("Conservative Analyst", {"hf_rv", "straddle_close", "straddle_settle"}, set()),
    ],
)
def test_role_material(role, needed, excluded):
    p = packet()
    v = wire(p, role)
    fields = {c["field"] for c in v["cards"].values()}
    assert needed <= fields and not excluded & fields
    assert len(v["cards"]) < len(p["cards"])


def test_public_views_reconstruct_and_do_not_mutate():
    from tradingagents.graph.review_context import restore_cards

    p = packet()
    original = deepcopy(p)
    all_refs = set()
    for role in graph.ROLES:
        v = wire(p, role)
        refs = set(v["cards"])
        all_refs.update(refs)
        assert restore_cards(v) == {k: p["cards"][k] for k in refs}
        assert set(v["allowed_supports"]) == refs - set(p["required_constraints"])
        assert (
            v["required_constraints"] == p["required_constraints"] and set(p["required_constraints"]) <= refs
        )
        assert v["policy"] == graph.rules(p) and v["scope"] == p["scope"]
        assert all(set(row["refs"]) <= refs for row in v.get("verified_volatility", []))
        if role == "Portfolio Manager":
            assert refs == set(p["cards"])
    assert all_refs == set(p["cards"]) and p == original


def test_reject_hidden_citation_then_retry_with_same_view():
    p = packet()
    name = "Fundamentals Analyst"
    messages = graph.prompt(p, name, [])
    events = []
    calls = []
    hidden = next(k for k, c in p["cards"].items() if c["field"] == "hf_rv")
    allowed = next(k for k, c in p["cards"].items() if c["field"] == "basis")

    class Model:
        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, msg):
            calls.append(msg)
            return {"parsed": opinion(p, hidden if len(calls) == 1 else allowed)}

    out, _ = invoke_role(Model(), graph.Opinion, graph.check, messages, name, p, events)
    assert [e["result"] for e in events] == ["citation_or_rule", "ok"]
    assert out["supports"] == [allowed] and calls[1][:2] == calls[0] and hidden not in str(calls)


def test_gate_rechecks_visible_set_even_for_real_reference():
    p = packet()
    hidden = next(k for k, c in p["cards"].items() if c["field"] == "hf_rv")
    turns: list[dict] = [
        dict(role=r, packet_id=p["packet_id"], opinion=opinion(p, wire(p, r)["allowed_supports"][0]))
        for r in graph.ROLES
    ]
    assert graph.decide(p, turns)["final_trade_decision"] == "NO_SIGNAL"
    turns[1]["opinion"]["supports"] = [hidden]
    with pytest.raises(ValueError, match="citation"):
        graph.decide(p, turns)


def test_missing_specialty_keeps_observation_and_veto():
    p = packet()
    p["cards"] = {k: c for k, c in p["cards"].items() if c["field"] in ("hf_rv", "historical_veto")}
    for role in graph.ROLES:
        w = wire(p, role)
        assert len(w["allowed_supports"]) == 1 and len(w["required_constraints"]) == 1


def test_distinct_views_same_polarity_and_repeated_falsifier():
    p = packet()
    v = opinion(p, next(iter(p["cards"])))
    turns = [
        dict(role=r, opinion=dict(v, stance=s))
        for r, s in [("Bull Researcher", "POSITIVE"), ("Bear Researcher", "NEGATIVE")]
    ]
    prior = wire(p, "Portfolio Manager", turns)["prior"]
    assert [a["stance"] for a in prior] == ["POSITIVE", "NEGATIVE"]
    assert str(prior).count(v["falsifier"]) == 1 and "falsifier_ref" in prior[1]


def test_role_instructions_follow_evidence_and_retry_scope():
    p = packet()
    market = wire(p, "Market Analyst")
    assert not {"contract_rv", "month_iv", "volatility", "hf_rv"} & {
        c["field"] for c in market["cards"].values()
    }
    assert "contract_rv" not in graph.prompt(p, "Market Analyst", [])[0][1]
    assert "千吨" in graph.prompt(p, "Fundamentals Analyst", [])[0][1]
    assert "contract_rv" in graph.prompt(p, "Trader", [])[0][1]
    assert not market["verified_volatility"]
    r = next(k for k, c in p["cards"].items() if c["field"] == "warrants")
    fake = dict(
        role="Bull Researcher", opinion=dict(opinion(p, r), reason="仓单观察 " + r, stance="POSITIVE")
    )
    assert r not in str(graph.prompt(p, "Trader", [fake]))
    assert "仓单观察" in str(graph.prompt(p, "Trader", [fake]))
    assert r in str(graph.prompt(p, "Portfolio Manager", [fake]))


def test_non_panel_remains_full_and_unknown_constraints_kept():
    p = packet()
    p["scope"]["modules"] = ["commodity"]
    w = wire(p, "Market Analyst")
    assert w["cards"] == p["cards"] and "card_defaults" not in w
    p = packet()
    p["scope"]["symbols"].append("CU2702.SHF")
    assert wire(p, "Fundamentals Analyst")["cards"] == p["cards"]
    p = packet()
    hidden = next(k for k, c in p["cards"].items() if c["field"] == "hf_rv")
    p["cards"][hidden]["use"] = "descriptive_only"
    p["required_constraints"].append(hidden)
    for role in graph.ROLES:
        w = wire(p, role)
        assert (
            hidden in w["cards"]
            and hidden not in w["allowed_supports"]
            and hidden in w["required_constraints"]
        )


def test_conflicting_metadata_and_tampered_wire():
    from tradingagents.graph.review_context import restore_cards

    p = packet()
    first = next(iter(p["cards"].values()))
    c = deepcopy(first)
    c.update(source=["other"], scope="CU2702.SHF", known_at="2026-12-18T20:00:00+08:00", period="20261217")
    p["cards"]["E5000000000"] = c
    name = "Market Analyst"
    messages = graph.prompt(p, name, [])
    w = json.loads(messages[1][1])
    assert restore_cards(w)["E5000000000"] == c
    w["cards"]["E5000000000"]["source"] = ["bad"]
    messages[1] = ("human", json.dumps(w))

    class Never:
        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, m):
            pytest.fail("tampered prompt sent")

    with pytest.raises(ValueError, match="invalid role context"):
        invoke_role(Never(), graph.Opinion, graph.check, messages, name, p, [])


@pytest.mark.parametrize(
    "text,ok",
    [
        ("仓单减少9365手", False),
        ("仓单减少9,365吨，席位净多295手", True),
        ("周库存和仓单单位不同", False),
        ("仓单、周库存日期不同，单位均为吨", True),
        ("近端现货贴水，近月偏紧", False),
        ("现货较期货升水，若现货转为贴水需复核", True),
        ("买卖双方跨式净额也随标记翻转", False),
        ("两套跨式回放净额亦随标记反向", False),
        ("IV与RV大小关系反转；跨式净损益未翻转", True),
        ("若未来跨式净损益随标记翻转，复核假设", True),
    ],
)
def test_separate_inventory_basis_and_ledger(text, ok):
    from tradingagents.graph.review_context import require_visible

    p = packet()
    for card in p["cards"].values():
        if card["field"] == "basis":
            card["values"] = {"legs.anchor.spot_minus_futures": 3215}
        if card["field"].startswith("straddle_"):
            card["values"] = {"buyer_net": -200, "seller_net": 130}
    op = opinion(p, next(iter(p["cards"])))
    op["reason"] = text
    if ok:
        require_visible(op, p, "Portfolio Manager")
    else:
        with pytest.raises(ValueError, match="numeric"):
            require_visible(op, p, "Portfolio Manager")


def test_direction_comes_from_each_side_and_the_data():
    from tradingagents.graph.review_context import require_visible

    p = packet()
    for card in p["cards"].values():
        if card["field"] == "basis":
            card["values"] = {"legs.anchor.spot_minus_futures": -2}
        if card["field"] == "straddle_close":
            card["values"] = {"buyer_net": -80, "seller_net": -10}
        if card["field"] == "straddle_settle":
            card["values"] = {"buyer_net": 50, "seller_net": -100}
    op = opinion(p, next(iter(p["cards"])))
    op["reason"] = "现货贴水，跨式买方净额随标记翻转"
    require_visible(op, p, "Trader")
    for op["reason"] in ("现货升水", "跨式卖方净额随标记翻转"):
        with pytest.raises(ValueError, match="numeric"):
            require_visible(op, p, "Trader")


@pytest.mark.parametrize(
    "phrase,valid",
    [
        ("25日1分钟RV 0.3445，连续部分0.3119", False),
        ("日频RV与5分钟RV不可混淆", True),
        ("若CU2701结算IV回落至5日结算RV下方", False),
        ("结算IV与同窗收盘RV的差值为正", True),
        ("跨式买卖双方账面符号随收盘/结算口径而变", False),
        ("跨式买卖双方账面符号未变，净额大小有变化", True),
        ("跨式净额随标记变化，IV与RV大小关系翻转", True),
    ],
)
def test_cited_clock_and_ledger_not_interchangeable(phrase, valid):
    from tradingagents.graph.review_context import require_visible

    p = packet()
    for c in p["cards"].values():
        if c["field"].startswith("straddle_"):
            c["values"] = {"buyer_net": -100, "seller_net": 80}
    op = opinion(p, next(k for k, c in p["cards"].items() if c["field"] == "hf_rv"))
    op["reason"] = phrase
    if valid:
        require_visible(op, p, "Conservative Analyst")
    else:
        with pytest.raises(ValueError, match="numeric"):
            require_visible(op, p, "Conservative Analyst")


@pytest.mark.parametrize(
    "claim,valid",
    [
        ("仓单减9365吨，注销13406吨", False),
        ("仓单余额为13,406吨，不表示注销量。", True),
        ("若未来披露注销量为14000吨，再核对仓单变动。", True),
        ("CU2701两套跨式净额均负，结算端亏损更大且换手更高", False),
        ("CU2701结算端换手与成本更高", False),
        ("CU2701结算端换手与成本更低", True),
        ("CU2701收盘口径费用较高", True),
        ("CU2701结算端损失更大", True),
        ("周库存同期增10057吨，仓单减9365吨", False),
        ("周库存增10057吨，仓单减9365吨，两者不同日", True),
    ],
)
def test_warrant_stock_is_not_flow_and_cost_is_not_pnl(claim, valid):
    from tradingagents.graph.review_context import require_visible

    p = packet()
    for c in p["cards"].values():
        if c["field"] == "warrants":
            c["values"] = {"change": -9365, "volume": 13406}
        if c["field"] == "weekly_stock":
            c["period"] = "2026-12-11"
        if c["field"] == "straddle_close":
            c["values"] = {"turnover": 16, "fees": 1800}
        if c["field"] == "straddle_settle":
            c["values"] = {"turnover": 8, "fees": 1200}
    op = opinion(p, next(iter(p["cards"])))
    op["reason"] = claim
    if valid:
        require_visible(op, p, "Portfolio Manager")
    else:
        with pytest.raises(ValueError, match="numeric"):
            require_visible(op, p, "Portfolio Manager")
