"""No network or production inputs: validate citations, gates, and graph/role coverage."""

import json
from types import SimpleNamespace

import pytest

from tests.test_commodity_research import data as data
from tests.test_research_equities import AT, CODE, D
from tests.test_research_equities import market as market
from tradingagents.graph.conditional_logic import ConditionalLogic
from tradingagents.graph.evidence_graph import ROLES, Opinion
from tradingagents.graph.setup import GraphSetup
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.local_research import evidence as ev
from tradingagents.local_research import feedback


class Fake:
    def __init__(self, invalid=None):
        self.prompts = []
        self.invalid = invalid

    def with_structured_output(self, cls, include_raw):
        assert cls is Opinion and include_raw
        return self

    def invoke(self, messages):
        p = json.loads(messages[1][1])
        self.prompts.append(p)
        if self.invalid == "error":
            raise RuntimeError("not-for-archive")
        v = dict(
            stance="POSITIVE",
            supports=p["allowed_supports"][:1],
            constraints=p["required_constraints"],
            confidence=70,
            reason="基本面存在改善的可能",
            falsifier="若利润转负则需要重估",
        )
        if self.invalid == "invent":
            v["supports"] = ["E0000000000"]
        if self.invalid == "omit":
            v["constraints"] = []
        if self.invalid == "invert":
            v["supports"] = p["required_constraints"]
        if self.invalid == "score":
            v["confidence"] = 101
        return dict(parsed=Opinion(**v), raw=SimpleNamespace(response_metadata={"model_name": "test"}))


def graph(mode=None):
    fake = Fake(mode)
    g = object.__new__(TradingAgentsGraph)
    g.research_analysts = ("market", "fundamentals", "news", "social")
    g.graph_setup = GraphSetup(
        fake, fake, {}, ConditionalLogic(max_debate_rounds=1, max_risk_discuss_rounds=1)
    )
    return g, fake


def run(g, root, **kw):
    state, signal = g.propagate(CODE, D, question="生益科技", as_of=AT, evidence_archive=root, **kw)
    assert signal is None
    return state["evidence_review"]


def rejected(*a, **kw):
    return dict(
        scope=CODE,
        reviewed_at="2026-12-16T16:00:00+08:00",
        hypothesis="对照检验",
        target="open_to_close",
        falsifier="零基准更好",
        train_n=21,
        test_n=12,
        rmse=0.3,
        baseline_rmse=0.2,
        mean_baseline_rmse=0.18,
        half_mse_gains=[-0.1, 0.02],
        worst_leave_one_out_gain=-0.1,
        verdict="REJECTED",
        verification="fixture",
        evidence_digest="3" * 64,
        sample_end=D,
    )


def test_reviewed_graph_scope_and_veto(market, monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "reviewed", rejected)
    g, f = graph()
    result = run(g, tmp_path, alpha_evidence="sample", task="private-note-123")
    assert result["status"] == "REVIEWED" and result["decision"]["final_trade_decision"] == "NO_SIGNAL"
    assert [t["role"] for t in result["turns"]] == list(ROLES)
    assert all(x["cards"] == result["packet"]["cards"] and x["required_constraints"] for x in f.prompts)
    assert all(x["prior"] for x in f.prompts[1:])
    assert "private-note-123" not in str(f.prompts)
    assert result["reference"] == ev.checksum(feedback.read(tmp_path, "decision", result["reference"]))
    assert not result["decision"]["execution_allowed"] and result["decision"]["research_view"] is None


@pytest.mark.parametrize("mode", ["invent", "omit", "invert", "score", "error"])
def test_failed_roles_never_approved_or_reused(market, monkeypatch, tmp_path, mode):
    monkeypatch.setattr(ev, "reviewed", rejected)
    g, f = graph(mode)
    result = run(g, tmp_path, alpha_evidence="sample")
    assert (
        result["status"] == "FAILED"
        and result["stage"] == "roles"
        and result["decision"]["final_trade_decision"] == "ABSTAIN"
    )
    assert "not-for-archive" not in str(result)
    assert not ev.previous_experiments(tmp_path, ev.public_request(CODE, AT, trade_date=D, task="new"))


def test_no_stale_or_wrong_scope_reuse(market, monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "reviewed", rejected)
    monkeypatch.setattr(feedback, "stamp", lambda: "2026-12-17T12:00:01+08:00")
    g, _ = graph()
    one = run(g, tmp_path, alpha_evidence="x", task="A")
    assert one["status"] == "REVIEWED"
    monkeypatch.setattr(feedback, "stamp", lambda: "2026-12-18T12:00:01+08:00")

    def seen(sym, t):
        return ev.previous_experiments(tmp_path, ev.public_request(sym, t, trade_date=D, task="B"))

    assert not seen(CODE, AT) and not seen("002384.SZ", "20261217") and len(seen(CODE, "20261217")) == 1
    p = ev.prepare("生益科技 AlphaLab 预测", "20261217", trade_date=D, experience=tmp_path, task="B")
    ordinary = ev.prepare("生益科技估值", "20261217", trade_date=D, experience=tmp_path, task="C")
    assert not ordinary["required_constraints"]
    assert "historical_veto" in {c["field"] for c in p["cards"].values()}
    path = tmp_path / "decision" / (one["reference"] + ".json")
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        seen(CODE, "20261217")


def test_privacy_and_missing_input(market, tmp_path):
    g, f = graph()
    for kw in (dict(account="private"), dict(state_dir=tmp_path), dict(note="private"), dict(resume=True)):
        with pytest.raises(ValueError):
            run(g, tmp_path, **kw)
    with pytest.raises(ValueError):
        ev.prepare("我的持仓", AT, trade_date=D)
    p = run(g, tmp_path, alpha_evidence=tmp_path / "absent")
    assert p["stage"] == "verification" and p["status"] == "FAILED"
    assert not f.prompts
    with pytest.raises(ValueError):
        g.propagate(CODE, D, alpha_evidence="x")


def test_no_implicit_alpha_or_network(market, monkeypatch, tmp_path):
    monkeypatch.setattr(ev, "reviewed", lambda *a: pytest.fail("unrequested alpha"))
    g, f = graph()
    state, signal = g.propagate(CODE, D, question="生益科技", as_of=AT)
    assert state["final_trade_decision"] == "LOCAL_RESEARCH_ONLY" and not f.prompts
    out = run(g, tmp_path)
    assert out["status"] == "REVIEWED" and out["decision"]["final_trade_decision"] == "ABSTAIN"
    assert not out["packet"]["required_constraints"]


def test_copper_uses_optional_overlay(data):
    p = ev.prepare("铜供需", AT, trade_date=D)
    assert "options" not in p["scope"]["modules"] and "supply_demand" in {
        c["field"] for c in p["cards"].values()
    }
    assert all(c["known_at"] <= AT for c in p["cards"].values())


def test_no_experiment_veto_on_valuation_only(market, tmp_path, monkeypatch):
    monkeypatch.setattr(ev, "previous_experiments", lambda *a: pytest.fail("unrelated experiment leakage"))
    p = ev.prepare("生益科技财报与估值", AT, trade_date=D, experience=tmp_path)
    assert not p["required_constraints"] and p["scope"]["focus"] == ["earnings", "valuation"]


def test_hypothesis_not_a_buy_signal(market, tmp_path, monkeypatch):
    def provisional(*a, **kw):
        return dict(rejected(), verdict="PROVISIONAL")

    monkeypatch.setattr(ev, "reviewed", provisional)
    g, f = graph()
    out = run(g, tmp_path, alpha_evidence="controlled")
    assert out["status"] == "REVIEWED" and out["decision"]["final_trade_decision"] == "ABSTAIN"
    assert out["decision"]["excluded_signals"] == []
    assert all(t["opinion"]["constraints"] for t in out["turns"])


def test_requires_full_panel_and_future_cutoff_forbidden(market, tmp_path):
    from tradingagents.graph.evidence_graph import decide

    with pytest.raises(ValueError):
        ev.prepare(CODE, "20990101", trade_date=D)
    g, _ = graph()
    out = run(g, tmp_path)
    with pytest.raises(ValueError):
        decide(out["packet"], out["turns"][-1:])


def test_archive_pin_cannot_admit_fabricated_bundle(market, tmp_path):
    target = tmp_path / "result"
    target.mkdir()
    (tmp_path / "input").mkdir()
    for file in ["observations", "evidence", "metrics", "predictions"]:
        (target / (file + ".json")).write_text("{}")
    (tmp_path / "input" / "frozen.json").write_text("{}")
    with pytest.raises(ValueError, match="digest mismatch"):
        ev.prepare(CODE, AT, trade_date=D, alpha=target, archive_pin="a" * 64)
