"""Isolated controls, not market observations."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tradingagents.local_research import locked_review as x


def fixture():
    s = dict(
        symbols=["AL2701.SHF"],
        as_of="2026-12-19T07:15:31+08:00",
        day="20261218",
        modules=["commodity", "options"],
        mode="retrospective",
        iv_mode="review",
    )
    p: dict = dict(
        schema="review.v1",
        task_id="task",
        scope=s,
        cards={},
        limits=["MARKS_NOT_FILLS"],
        required_constraints=[],
    )
    rv = dict(start=20261211, end=20261218, annualization=252, observations=5, value=0.25)
    iv = dict(
        atm_iv=0.2,
        rv_term=0.25,
        term_trading_days=5,
        settle_iv=0.3,
        expiry=20261225,
        spread_term_vp=-5.0,
        settle_spread_vp=5.0,
    )
    for k, v in [
        ("spot", dict(value=20100)),
        ("future", dict(close=20000)),
        ("basis", {"legs.anchor.spot_minus_futures": 100}),
        ("warrants", dict(change=-10, volume=100)),
        ("futures_trend", {"windows.5.price_change_pct": 0.5}),
        ("volatility", iv.copy()),
        ("month_iv", iv),
        ("contract_rv", dict(rv, frequency_days=1)),
        ("hf_rv", dict(rv, minutes=5, value=0.12, continuous=0.1)),
    ]:
        p["cards"][k] = dict(
            field=k, scope=s["symbols"][0], period=s["day"], known_at=s["as_of"], values=v, use="observation"
        )
    return p


def seal(p):
    p["cards"] = {"E" + x.evidence.checksum([p["scope"], v])[:10]: v for v in p["cards"].values()}
    p["packet_id"] = x.evidence.checksum({k: v for k, v in p.items() if k != "packet_id"})
    return p


def opinion():
    return dict(
        price_focus="basis",
        vol_focus="iv_day",
        caveat="warrant",
        direction="UNCLEAR",
        vol_view="UNCLEAR",
        trade_supported=False,
        mechanism="即期交付需求可能暂时造成现货与远期定价的分化。",
        alternative="可交割库存的变化也可能源于仓储安排而非消费。",
        watch="iv_day",
        horizon="next_close",
        invalidate="turn_positive",
    )


def test_signs_units_and_alerts():
    out = x.lock(seal(fixture()))
    z = out["facts"]
    assert len(z) == 8 and z["basis"]["unit"] == "元/吨" and z["warrant"]["unit"] == "吨"
    assert (
        z["iv_day"]["value"] == pytest.approx(-5)
        and z["iv_5min"]["value"] == pytest.approx(8)
        and len(z["iv_5min"]["refs"]) == 3
    )
    assert "DIVERGENCE:iv_day:settle_day" in out["alerts"] and z["pnl_close"]["value"] is None
    assert x.explain(opinion(), out)["trade_supported"] is False


@pytest.mark.parametrize(
    "bad",
    [
        dict(minutes=15),
        dict(observations=20),
        dict(start=20261210),
        dict(end=20261217),
        dict(annualization=365),
    ],
)
def test_wrong_window_is_not_a_substitute(bad):
    p = fixture()
    p["cards"]["hf_rv"]["values"].update(bad)
    f = x.lock(seal(p))["facts"]
    assert f["iv_5min"]["sign"] == "NA" and not f["iv_5min"]["refs"] and f["iv_day"]["sign"] == "NEG"


@pytest.mark.parametrize(
    "bad", [dict(scope="AL2702.SHF"), dict(use="descriptive_only"), dict(period="20261217")]
)
def test_wrong_source(bad):
    p = fixture()
    p["cards"]["basis"].update(bad)
    assert x.lock(seal(p))["facts"]["basis"]["value"] is None


def test_invalid_card_or_binding():
    p = fixture()
    p["cards"]["basis"]["known_at"] = "2026-12-19T12:00:00+08:00"
    with pytest.raises(ValueError):
        x.lock(seal(p))
    p = seal(fixture())
    p["scope"]["day"] = "20261215"
    with pytest.raises(ValueError):
        x.lock(p)
    p = seal(fixture())
    req = dict(symbol="AL2702.SHF", modules=p["scope"]["modules"], task_id="task")
    with pytest.raises(ValueError):
        x.bind(req, p)
    p["cards"]["E0000000000"] = p["cards"].pop(next(iter(p["cards"])))
    p["packet_id"] = x.evidence.checksum({k: v for k, v in p.items() if k != "packet_id"})
    with pytest.raises(ValueError):
        x.lock(p)


@pytest.mark.parametrize(
    "wrong",
    [
        dict(mechanism="可能存在１２吨交割需求"),
        dict(mechanism="可能上涨一百万元"),
        dict(caveat="pnl_close"),
        dict(watch="bad"),
        dict(invalidate="turn_negative"),
        dict(trade_supported=True),
        dict(refs=["other"]),
        dict(price_focus="pnl_settle"),
    ],
)
def test_model_has_no_write_access(wrong):
    with pytest.raises(ValueError):
        x.explain(dict(opinion(), **wrong), x.lock(seal(fixture())))


def test_contradiction_no_call(tmp_path, monkeypatch):
    p = fixture()
    p["cards"]["spot"]["values"]["value"] = 19998
    monkeypatch.setattr(x, "primary", lambda *_: pytest.fail("no model"))
    res = x.review(seal(p), tmp_path)
    assert (
        res["status"] == "FACTS_ONLY"
        and not res["attempts"]
        and res["locked"]["facts"]["basis"]["status"] == "CONFLICT"
    )


@pytest.mark.parametrize("case", ["success", "transport", "bad"])
def test_single_pass_and_separate_ledger(tmp_path, monkeypatch, case):
    p = seal(fixture())
    calls = []

    def invoke(payload, event):
        calls.append(payload)
        assert "cards" not in payload
        if case == "transport":
            raise OSError("redacted")
        return dict(opinion(), watch="imaginary") if case == "bad" else opinion()

    monkeypatch.setattr(x, "primary", invoke)
    result = x.review(p, tmp_path)
    obj = x.verify(tmp_path, result["reference"], p)
    assert (
        len(calls) == len(obj["attempts"]) == 1
        and not (tmp_path / "decision").exists()
        and not obj["execution_allowed"]
    )
    assert (obj["status"] == "EXPLAINED") == (case == "success") and (result["opinion"] is None) == (
        case != "success"
    )
    assert "redacted" not in str(obj) and obj["locked"] == x.lock(p)
    f = next((tmp_path / "locked").glob("*.json"))
    f.write_bytes(f.read_bytes() + b" ")
    with pytest.raises(ValueError):
        x.verify(tmp_path, result["reference"], p)


def test_primary_does_not_use_fallback(monkeypatch):
    from tradingagents import finance_policy, finance_router

    monkeypatch.setattr(
        finance_policy, "read_policy", lambda: ((("deepseek", "first"), ("kimi-coding", "second")), 7)
    )

    class Router:
        def __init__(self, policy):
            assert policy == ((("deepseek", "first"),), 7)

        def route(self, path, data):
            raise OSError

    monkeypatch.setattr(finance_router, "Router", Router)
    with pytest.raises(OSError):
        x.primary({}, {})


def test_manual_panel_dispatch(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location(
        "review_cli", Path(__file__).resolve().parents[1] / "scripts/review_evidence.py"
    )
    assert spec and spec.loader
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    packet = seal(fixture())
    s = packet["scope"]
    calls = []
    req = dict(
        symbol=s["symbols"][0],
        trade_date=s["day"],
        task_id="task",
        as_of=s["as_of"],
        modules=s["modules"],
        iv_mode="review",
    )
    monkeypatch.setattr(cli.evidence, "public_request", lambda *a, **kw: req)
    monkeypatch.setattr(cli.evidence, "prepare", lambda *a, **kw: packet)

    def reader(*args):
        calls.append("single")
        return opinion()

    monkeypatch.setattr(x, "primary", reader)

    class Graph:
        def __init__(self, config):
            calls.append("panel")

        def propagate(self, *a, **kw):
            return {"evidence_review": {"status": "REVIEWED"}}, None

    monkeypatch.setitem(
        sys.modules, "tradingagents.graph.trading_graph", SimpleNamespace(TradingAgentsGraph=Graph)
    )
    args = ["cli", "example", "--archive", str(tmp_path), "--as-of", s["as_of"], "--trade-date", s["day"]]

    def invoke(*extra):
        monkeypatch.setattr(sys, "argv", args + list(extra))
        return cli.main()

    assert invoke() == 0 and not calls and json.loads(capsys.readouterr().out) == packet
    with pytest.raises(SystemExit):
        invoke("--panel")
    with pytest.raises(SystemExit):
        invoke("--live", "--pan")
    assert invoke("--live") == 0 and calls == ["single"]
    assert invoke("--live", "--panel") == 0 and calls == ["single", "panel"]


def test_bad_receipt_unit_and_no_implicit_month(tmp_path, monkeypatch):
    p = fixture()
    p["cards"]["warrants"]["values"]["unit"] = "手"
    assert x.lock(seal(p))["facts"]["warrant"]["status"] == "CONFLICT"
    assert not x.eligible(dict(symbol="CU", modules=["commodity", "options"]))
    assert not x.eligible(dict(symbol="CU2701.SHF", modules=["commodity"]))


def test_mismatched_reference_and_input_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(x, "primary", lambda *args: opinion())
    p = seal(fixture())
    res = x.review(p, tmp_path)
    obj = x.feedback.read(tmp_path, "locked", res["reference"])
    obj["opinion"]["links"]["basis"] = ["E0123456789"]
    with pytest.raises(ValueError, match="invalid reading"):
        x.verify(tmp_path, x.feedback.write(tmp_path, obj), p)
    obj = x.feedback.read(tmp_path, "locked", res["reference"])
    obj["model_input_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="policy drift"):
        x.verify(tmp_path, x.feedback.write(tmp_path, obj), p)


def test_duplicate_anchor_and_veto_never_call(tmp_path, monkeypatch):
    monkeypatch.setattr(x, "primary", lambda *a: pytest.fail("no auto upgrade"))
    p = fixture()
    p["cards"]["second"] = dict(p["cards"]["basis"], values={"legs.anchor.spot_minus_futures": 101})
    assert x.review(seal(p), tmp_path)["error"] == "conflict_or_constraint"
    p = fixture()
    p["cards"]["warrants"]["use"] = "veto"
    v = x.review(seal(p), tmp_path)
    assert not v["attempts"] and "EXPERIMENT_REJECTED" in v["policy"]["blockers"]


@pytest.mark.parametrize(
    "phrase",
    [
        "这一分化可能来自交割约束或企业的临时备货。",
        "另一种可能是交割成本与资金占用的季节变化。",
        "若风险补偿有限，报价也可能相对克制。",
        "收盘隐含波动率低于同窗日频已实现波动率，可能源于事件溢价回落。",
    ],
)
def test_prose_not_quantities(phrase):
    assert x.explain(dict(opinion(), mechanism=phrase), x.lock(seal(fixture())))["links"]


@pytest.mark.parametrize(
    "phrase",
    [
        "另一种可能为仓单实际只有一克或一手。",
        "若高频采样可能需要改用一分钟的连续波动。",
        "若现货贴水导致供需变化，流动性溢价可能失真。",
        "收盘隐含波动率高于日频已实现波动率，可能源于事件溢价。",
        "结算隐含波动率高于同窗日频已实现波动率，可能源于风险。",
        "若递延相对偏紧，可能只是国内升贴水。",
        "若交易窗口出现，可以考虑做多跨式组合。",
        "若基差走阔则可能提供偏强信号。" * 15,
    ],
)
def test_prose_reject_wrong_or_unbound(phrase):
    with pytest.raises(ValueError):
        x.explain(dict(opinion(), mechanism=phrase), x.lock(seal(fixture())))
