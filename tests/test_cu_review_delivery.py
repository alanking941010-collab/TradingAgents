"""Contract tests for paired host reads, dated evidence and report replay."""

import json
import sqlite3
from copy import deepcopy

import pytest

from tradingagents.graph.review_quality_gate import validate_quality
from tradingagents.local_research import evidence, reporting, store

DAY = "20261218"
CUT = "2026-12-19T08:13:54+08:00"
QUESTION = "沪铜期权IV与RV，对冲和基本面"
PARAMS = dict(as_of=CUT, trade_date=DAY, symbol="CU2701", task="pair", iv_mode="review")


@pytest.mark.parametrize("dbname", ["TUSHARE", "METALS"])
def test_io_not_presented_as_missing_anchor(monkeypatch, dbname):
    def fail(name):
        if name == dbname:
            raise sqlite3.OperationalError("disk I/O error")
        raise FileNotFoundError("no fixture")

    monkeypatch.setattr(store, "_connect", fail)
    with pytest.raises(ValueError, match="source unavailable: " + dbname + "[: ]"):
        evidence.prepare(QUESTION, **PARAMS)


def test_exact_day_cannot_be_replaced_by_prior_day(monkeypatch):
    req = evidence.public_request(QUESTION, **PARAMS)
    data = {"future": {"close": 101, "trade_date": "20261217"}}
    sources = [dict(field="future", source="test", known_at=CUT)]
    packet = dict(
        req,
        data=data,
        sources=sources,
        status="LIMITED",
        limits=["PRIOR_DATE:future:20261217"],
        vintage=dict(source_versions_sha256=evidence.checksum([sources, data]), mode="retrospective"),
    )
    monkeypatch.setattr(evidence, "research", lambda *a, **kw: packet)
    with pytest.raises(ValueError, match="missing exact market anchor:.*20261218"):
        evidence.prepare(QUESTION, **PARAMS)


def fixture():
    scope = dict(
        symbols=["CU2701.SHF"], day=DAY, modules=["commodity", "options"], as_of=CUT, mode="retrospective"
    )
    cards = {}
    for i, close in enumerate((101, 100, 99, 98), 1):
        cards[f"E{i:010x}"] = dict(
            field="curve",
            period=DAY,
            scope=f"CU270{i}.SHF",
            values=dict(close=close),
            source=["test"],
            known_at=CUT,
            use="observation",
        )
    return scope, cards


@pytest.mark.parametrize(
    "text",
    [
        "若CU2701跌破CU2702，整条曲线转为Contango。",
        "若CU2702或CU2703收盘高于CU2701（曲线转Contango），则重审。",
        "若CU2701收盘价回落至CU2702或CU2703收盘之下（Backwardation转为Contango），则重审。",
        "仓单净降（20261219发布），周库存增加。",
        "周库存于2026-12-19公布。",
        "known_at为官方发布时间",
        "盘中跳空抬高样本波动。",
        "本期跳空来自夜盘。",
        "跳空集中在隔夜。",
    ],
)
@pytest.mark.parametrize("key", ["reason", "falsifier"])
def test_ungrounded_claims(text, key):
    scope, cards = fixture()
    op = {"reason": "收盘曲线近高远低", "falsifier": "若后续结构改变则复核", "supports": list(cards)}
    op[key] = text
    with pytest.raises(ValueError, match="numeric"):
        validate_quality(op, scope, cards, "Portfolio Manager")


@pytest.mark.parametrize(
    "text",
    [
        "若CU2701跌破CU2702，仅该月差转为Contango。",
        "若CU2701跌破CU2702，近强远弱假设被推翻。",
        "若全部相邻远月均高于近月，整条曲线转为Contango。",
        "截至2026-12-19可见，无法确定官方发布时间。",
        "总RV不能定位盘中跳空，也不能判定是隔夜跳空。",
        "若出现隔夜跳空，对冲可能留下风险。",
    ],
)
def test_valid_limits_and_local_claims(text):
    scope, cards = fixture()
    validate_quality(
        {"reason": "近高远低", "falsifier": text, "supports": list(cards)}, scope, cards, "Portfolio Manager"
    )


def test_no_private_review_route():
    with pytest.raises(ValueError, match="public"):
        reporting.generate(
            ["portfolio"],
            DAY,
            CUT,
            "unused",
            account="private",
            review_ref="0" * 64,
            review_root="unused",
            review_task="private",
            review_question=QUESTION,
        )


@pytest.mark.parametrize("change", ["status", "task", "trade_date", "symbol", "as_of", "version", "tamper"])
def test_review_rejects_mixed_input(tmp_path, monkeypatch, change):
    from tradingagents.local_research import feedback, review_report

    req = evidence.public_request(QUESTION, **PARAMS)
    snapshot = dict(task_id=req["task_id"], packet_id="version-one")
    rec = dict(kind="decision", status="REVIEWED", task_id=req["task_id"], packet=deepcopy(snapshot))
    if change == "status":
        rec["status"] = "FAILED"
    key = feedback.write(tmp_path, rec)
    if change == "version":
        snapshot["packet_id"] = "version-two"
    if change == "tamper":
        (tmp_path / "decision" / (key + ".json")).write_text(json.dumps(rec) + " ")
    opts = dict(symbol="CU2701", day=DAY, cut=CUT, task="pair", question=QUESTION)
    if change == "trade_date":
        opts["day"] = "20261217"
    if change == "symbol":
        opts["symbol"] = "CU2702"
    if change == "as_of":
        opts["cut"] = "2026-12-19T08:13:55+08:00"
    if change == "task":
        opts["task"] = "wrong"
    monkeypatch.setattr(evidence, "prepare", lambda *a, **kw: snapshot)
    with pytest.raises(ValueError):
        review_report.load_review(root=tmp_path, key=key, **opts)


@pytest.mark.parametrize(
    "condition,bad",
    [
        (
            "若CU2701收盘跌破CU2702或CU2703收盘（曲线转Contango），或仓单转增、现货升水明显收敛，则近月偏紧结构被推翻。",
            True,
        ),
        ("若CU2701跌破CU2702，原有近强远弱的曲线判断被推翻。", False),
        ("若CU2701跌破CU2702，只能说明局部月差转负，不能认定全部曲线转为Contango。", False),
        ("若CU2701跌破CU2702，整条曲线转为Contango，尚不能说明供需转松。", True),
    ],
)
def test_clause_scoped_reversal(condition, bad):
    scope, cards = fixture()
    op = dict(reason="近高远低", falsifier=condition, supports=list(cards))
    if bad:
        with pytest.raises(ValueError, match="local spread"):
            validate_quality(op, scope, cards, "Portfolio Manager")
    else:
        validate_quality(op, scope, cards, "Portfolio Manager")


@pytest.mark.parametrize(
    "text", ["2026-12-18仓单33258吨", "仓单截至20261218余额33258吨", "CU2702收盘与结算买卖双方净额符号相反"]
)
def test_no_ingestion_date_or_cross_side_comparisons(text):
    from tradingagents.graph.review_context import require_visible

    scope, cards = fixture()
    scope["day"] = "20261215"
    for i, (field, values) in enumerate(
        [
            ("month_iv", {}),
            ("warrants", dict(volume=33258)),
            ("straddle_close", dict(buyer_net=1100, seller_net=-3800)),
            ("straddle_settle", dict(buyer_net=3550, seller_net=-5650)),
        ],
        5,
    ):
        cards[f"E{i:010x}"] = dict(
            field=field,
            scope="CU2702.SHF" if i >= 7 else "CU2701.SHF",
            period="20261215",
            known_at="2026-12-18T05:03:06+08:00",
            values=values,
            source=["fixture"],
            use="observation",
        )
    with pytest.raises(ValueError, match="numeric"):
        require_visible(
            dict(reason=text, falsifier="若后续条件改变则复核", supports=["E0000000006"]),
            dict(scope=scope, cards=cards, required_constraints=[]),
            "Portfolio Manager",
        )


def test_required_hf_leads_bounded_retry_and_mark_pair():
    from tests.test_review_quality_gate import sample, say
    from tradingagents.graph import evidence_graph as eg
    from tradingagents.graph.review_output import invoke_role

    p = sample()
    role = "Conservative Analyst"
    cards = p["cards"]
    for i in range(10, 20):
        cards[f"E{i:010x}"] = dict(deepcopy(cards["E0000000006"]), scope="CU2702.SHF")
    for i, field in enumerate(("straddle_close", "straddle_settle"), 21):
        cards[f"E{i:010x}"] = dict(
            deepcopy(cards["E0000000006"]), field=field, values={"buyer_net": -20, "seller_net": 10}
        )
    msg = eg.prompt(p, role, [])
    w = json.loads(msg[1][1])
    duty = w["key_evidence"]["hf_rv"]
    assert w["priority_refs"][:3] == duty["refs"] + ["E0000000015", "E0000000016"]
    assert len(w["priority_refs"]) <= 6

    class Model:
        calls = []

        def with_structured_output(self, *args, **kwargs):
            return self

        def invoke(self, m):
            self.calls.append(m)
            return {
                "parsed": say(
                    duty["observation"] + "，日内对冲难覆盖隔夜跳空风险。", 7 if len(self.calls) == 1 else 6
                )
            }

    runner = Model()
    events = []
    invoke_role(runner, eg.Opinion, eg.check, msg, role, p, events)
    assert [a["result"] for a in events] == ["numeric_direction", "ok"]
    retry = runner.calls[-1][-1][1]
    assert duty["refs"][0] in retry and duty["observation"] in retry


def test_published_copy_drops_unverified_figures_and_keeps_excerpts():
    from tradingagents.local_research.review_report import excerpt

    text = (
        "仓单净增，削弱紧缺叙事。两套跨式买方净额方向一致。收盘买方净24950为正。CU2701结算93950与收盘持平。"
    )
    assert excerpt(text) == "仓单净增，削弱紧缺叙事。"
    assert not excerpt("客户口径净空。CU2701收盘低于CU2702则整条曲线转为Contango。")


def test_missing_settle_is_reported_without_backfill():
    from tradingagents.local_research.review_report import volatility_rows

    p = {
        "cards": {
            "x": {"field": "month_iv", "scope": "CU2704.SHF", "values": {"atm_iv": 0.23, "rv_term": 0.22}}
        }
    }
    d = {
        "verified_volatility": [
            dict(
                symbol="CU2704.SHF",
                iv_basis="close",
                observations=67,
                iv_pct=23.0,
                rv_close_pct=22.0,
                iv_minus_rv_points=1.0,
            )
        ]
    }
    rows = volatility_rows(p, d)
    assert len(rows) == 2 and rows[1][1] == "未核验" and "结算" in rows[1][0]
    d["verified_volatility"][0]["iv_minus_rv_points"] = -1.0
    with pytest.raises(ValueError):
        volatility_rows(p, d)
