"""Dated synthetic statements and scripted outputs: no network or private inputs."""

import json
from types import SimpleNamespace

import pytest

from tests.test_evidence_decisions import graph, run
from tests.test_research_equities import AT, CODE, D, S
from tests.test_research_equities import market as market
from tradingagents.graph.evidence_graph import ROLES, check
from tradingagents.local_research import evidence, feedback


def preview():
    return evidence.prepare("生益科技盈利与估值", AT, trade_date=D)


def cards(p):
    return {x["field"]: x for x in p["cards"].values()}


def test_every_role_gets_numeric_facts(market, tmp_path):
    # Three preceding dates; current value matches the middle historical PE.
    market.executemany(
        "insert into raw_daily_basic values(?,?,?,?,?,?,?)",
        [
            (CODE, day, 20, pe, 2, 0.16, S)
            for day, pe in [("20261211", 10), ("20261214", 20), ("20261215", 30)]
        ],
    )
    market.execute("update raw_income set oper_cost=310 where end_date='20260930'")
    market.execute("update raw_income set oper_cost=140 where end_date='20260630'")
    market.execute(
        "create table raw_fina_indicator(ts_code,end_date,ann_date,profit_dedt,update_flag,_ingested_at)"
    )
    market.executemany(
        "insert into raw_fina_indicator values(?,?,?,?,?,?)",
        [
            (CODE, "20260630", "20260810", 20, "1", S),
            (CODE, "20260930", "20261020", 52, "1", S),
            (CODE, "20260930", "20261031", 999, "1", "2026-12-18T01:00:00+08:00"),
        ],
    )
    market.commit()
    g, f = graph()
    res = run(g, tmp_path, task="not-for-publication")
    assert res["status"] == "REVIEWED"
    p = res["packet"]
    c = cards(p)
    assert len(f.prompts) == len(ROLES)
    assert all(msg["cards"] == p["cards"] for msg in f.prompts) and "not-for-publication" not in str(
        f.prompts
    )
    assert c["quarterly"]["period"] == "20260930"
    q = c["quarterly"]["values"]
    assert q["gross_margin_pct"] == pytest.approx((350 - 170) / 350 * 100)
    assert q["parent_profit_yoy_pct"] == pytest.approx(250) and q["deducted_parent_profit_cny"] == 32
    assert q["parent_net_margin_pct"] == pytest.approx(10)
    assert c["profit_bridge"]["values"]["revenue_effect_cny"] == pytest.approx(25)
    assert c["profit_bridge"]["values"]["margin_effect_cny"] == pytest.approx(0)
    assert c["peers"]["values"]["pe_ttm.n"] == 3 and c["peers"]["values"]["pe_ttm.median"] == 20
    assert c["valuation_history"]["values"]["pe_ttm.rank_pct"] == pytest.approx(50)
    assert c["cash_coverage"]["values"]["consolidated_profit_cny"] == 160
    assert c["cash_coverage"]["values"]["coverage_pct"] == 150
    assert "ttm.operating_cash" not in c["financials"]["values"]
    assert all(x["known_at"] <= AT for x in c.values())
    for card in c.values():
        assert all(type(x) in (int, float) for x in card["values"].values())
    s = preview()
    assert s["sensitivity"]["annual_profit_cny_at_pe_18"] == pytest.approx(1600 / 18)
    assert s["sensitivity"]["q4_required_cny_at_pe_18"] == pytest.approx(1600 / 18 - 60)
    assert s["sensitivity"]["profit_cny_for_10pct_at_pe_18"] == pytest.approx(1600 * 1.10 / 18)
    assert not s["required_constraints"]


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE raw_income SET n_income=NULL WHERE end_date='20251231'",
        "UPDATE raw_income SET n_income=-400 WHERE end_date='20260930'",
        "UPDATE raw_income SET n_income=-40 WHERE end_date='20260930'",
        "DELETE FROM raw_cashflow WHERE end_date='20260930'",
        "UPDATE raw_cashflow SET report_type='2' WHERE end_date='20250930'",
        "UPDATE raw_cashflow SET _ingested_at='2026-12-18T15:30:00+08:00' WHERE end_date='20251231'",
    ],
)
def test_invalid_coverage_never_falls_back_to_parent(market, sql):
    market.execute(sql)
    market.commit()
    p = preview()
    c = cards(p)
    assert "cash_coverage" not in c and "ttm.operating_cash" not in c["financials"]["values"]
    assert "CASH_COVERAGE_UNAVAILABLE" in p["limits"]


def answer(packet, reason):
    return dict(
        stance="WATCH",
        reason=reason,
        supports=[k for k, c in packet["cards"].items() if c["field"] == "cash_coverage"]
        or list(packet["cards"])[:1],
        constraints=packet["required_constraints"],
        confidence=50,
        falsifier="若下季利润率走低则重估",
    )


@pytest.mark.parametrize(
    "bad",
    [
        "经营现金流高于归母净利所以现金有保障",
        "经营现金流覆盖率为300%",
        "CFO / parent profit is 3",
        "现金覆盖率低于100%，因此需要谨慎",
    ],
)
def test_wrong_coverage(market, bad):
    p = preview()
    ok = answer(p, "盈利增长需要结合季度数据核实")
    with pytest.raises(ValueError):
        check(dict(ok, reason=bad), p)
    with pytest.raises(ValueError):
        check(dict(ok, falsifier=bad), p)


def test_retry_only_bear(market, tmp_path):
    g, f = graph()
    invoke = f.invoke
    attempt = []

    def transport(messages):
        role = json.loads(messages[1][1])["role"]
        attempt.append(role)
        if role == "Bear Researcher" and attempt.count(role) == 1:
            return dict(
                parsed=None,
                parsing_error=ValueError("do-not-record"),
                raw=SimpleNamespace(
                    response_metadata={"model_name": "fixture"}, usage_metadata={"total_tokens": 33}
                ),
            )
        return invoke(messages)

    f.invoke = transport
    result = run(g, tmp_path)
    assert result["status"] == "REVIEWED" and [t["role"] for t in result["turns"]] == list(ROLES)
    assert len(attempt) == len(ROLES) + 1 and attempt.count("Bear Researcher") == 2
    assert len(result["attempts"]) == len(attempt) and "do-not-record" not in str(result)
    trace = [t for t in result["attempts"] if t["role"] == "Bear Researcher"]
    assert [t["result"] for t in trace] == ["parse", "ok"] and trace[0]["usage"]["total_tokens"] == 33
    assert feedback.read(tmp_path, "decision", result["reference"])["attempts"] == result["attempts"]


@pytest.mark.parametrize("mode,count", [("error", 1), ("invent", 3), ("score", 3)])
def test_exhaustion(market, tmp_path, mode, count):
    g, f = graph(mode)
    result = run(g, tmp_path)
    assert result["status"] == "FAILED" and result["decision"] == {
        "execution_allowed": False,
        "final_trade_decision": "ABSTAIN",
    }
    assert (
        not result["turns"]
        and len(f.prompts) == len(result["attempts"]) == count
        and "not-for-archive" not in str(result)
    )


def test_verified_sentence_needs_its_own_citation_and_period(market):
    from tradingagents.graph.evidence_graph import prompt
    from tradingagents.graph.review_output import cash_facts

    p = preview()
    (fact,) = cash_facts(p)
    message = json.loads(prompt(p, "Bull Researcher", [])[1][1])
    assert message["verified_cash_coverage"] == [fact]
    text = fact["text"] + "盈利质量仍需观察。"
    op = answer(p, text)
    assert check(op, p)["reason"] == text
    for wrong in (
        text.replace("20260930", "20260630"),
        text.replace("150.00%", "300%"),
        text.replace("合并净利润", "归母净利润"),
        "并非" + text,
    ):
        with pytest.raises(ValueError):
            check(dict(op, reason=wrong), p)
    with pytest.raises(ValueError):
        check(dict(op, supports=list(p["cards"])[:1]), p)
    assert check(answer(p, "需要进一步核对现金分红政策"), p)
    assert "pe_ttm.rank_pct" not in cards(p)["valuation_history"]["values"]


def test_annual_uses_one_period_and_no_q4_projection(market):
    for table in ("income", "balancesheet", "cashflow"):
        market.execute(f"delete from raw_{table} where end_date>'20251231'")
    market.commit()
    p = preview()
    c = cards(p)
    assert c["cash_coverage"]["period"] == "20251231"
    assert c["cash_coverage"]["values"]["consolidated_profit_cny"] == 100
    assert not any(k.startswith("q4_") for k in p["sensitivity"])


def test_coverage_rejected_on_inconsistent_period_or_value(market):
    from tradingagents.graph.review_output import cash_facts

    p = preview()
    cf = cards(p)["cash_coverage"]
    cf["period"] = "20260630"
    with pytest.raises(ValueError):
        cash_facts(p)
    cf["period"] = "20260930"
    cf["values"]["coverage_pct"] = 999
    with pytest.raises(ValueError):
        cash_facts(p)


def test_wrong_basis_corrected_without_repeating_other_roles(market, tmp_path):
    g, f = graph()
    good = f.invoke
    bad = "经营现金流超过归母净利，因此利润有保障"
    seen = []

    def call(messages):
        prompt = json.loads(messages[1][1])
        assert bad not in str(messages)
        if prompt["role"] == "Research Manager":
            seen.append(prompt)
            if len(seen) == 1:
                # Use this request's references; another focus changes every card ID.
                return {"parsed": answer(prompt, bad)}
        return good(messages)

    f.invoke = call
    result = run(g, tmp_path)
    assert len(seen) == 2 and seen[0] == seen[1]
    assert result["status"] == "REVIEWED" and len(result["turns"]) == len(ROLES) and bad not in str(result)
    assert [x["result"] for x in result["attempts"] if x["role"] == "Research Manager"] == [
        "cash_basis",
        "ok",
    ]


def test_repeated_parse_failure_retains_only_prior_roles(market, tmp_path):
    g, f = graph()
    good = f.invoke

    def call(messages):
        if json.loads(messages[1][1])["role"] == "Bear Researcher":
            raise json.JSONDecodeError("bad-output", "hidden", 0)
        return good(messages)

    f.invoke = call
    result = run(g, tmp_path)
    assert result["status"] == "FAILED" and result["decision"]["final_trade_decision"] == "ABSTAIN"
    assert [x["role"] for x in result["turns"]] == list(ROLES)[:5]
    assert [x["attempt"] for x in result["attempts"] if x["result"] == "parse"] == [1, 2, 3]
    assert "hidden" not in str(result) and not result["decision"]["execution_allowed"]
