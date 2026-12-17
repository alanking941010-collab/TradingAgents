import pytest

from tests.test_commodity_research import CUT, D, update
from tests.test_commodity_research import data as data
from tests.test_portfolio_risk import CODES
from tests.test_portfolio_risk import case as case
from tests.test_research_8e import seed, statement
from tradingagents.local_research import feedback as fb
from tradingagents.local_research import render_brief, research, route


@pytest.mark.parametrize(
    "question,modules",
    [
        ("生益科技股东持仓", ["equity"]),
        ("600183.SH 股东持仓", ["equity"]),
        ("我的股票持仓", ["portfolio"]),
        ("铜价波动率", ["commodity"]),
        ("铜 IV", ["commodity", "options"]),
        ("铜库存与未来方向和波动率", ["commodity"]),
        ("生益科技的铜价风险", ["equity", "commodity"]),
        ("未知资产", []),
    ],
)
def test_router(question, modules):
    assert route(question, CUT)["modules"] == modules


def test_calendar_spread_exact_and_missing(data):
    for q, sign in [("CU2701 与 CU2702 价差", 1), ("CU2702与CU2701价差", -1)]:
        p = research(q, CUT, trade_date=D)
        assert p["data"]["calendar_spread"]["left_minus_right"] == 5 * sign
    update(data / "TUSHARE", "delete from raw_fut_daily where ts_code='CU2702.SHF'")
    p = research("CU2701 与 CU2702 价差", CUT, trade_date=D)
    assert p["status"] == "LIMITED" and "calendar_spread" not in p["data"]


def test_explicit_dates_and_unknown(data):
    r = route("2026-12-01至2026-12-16铜", CUT)
    assert (r["start_date"], r["trade_date"]) == ("20261201", D)
    assert "REQUESTED_WINDOW_INCOMPLETE" in research("近20日铜", CUT, trade_date=D)["limits"]
    with pytest.raises(ValueError):
        route("2026-12-18铜", CUT)
    with pytest.raises(ValueError):
        route("近20日铜", CUT, symbol="AU")
    assert research("CU2701与CU2702", CUT)["status"] == "NEEDS_INPUT"


def test_lookthrough_stress_requires_reconciled_nav(case):
    obj, db, dates, run = case
    seed(db)
    statement(obj)
    obj["security_themes"] = {CODES[0]: {"AI硬件": 1}, CODES[2]: {"其他": 1}}
    q = "我的组合AI硬件下跌15%净资产损失"
    d = run(q)["data"]["theme_stress"]
    assert d["loss_cny"] == pytest.approx([108, 121.5]) and d["nav_loss_pct"] == pytest.approx([21.6, 24.3])
    del obj["credit_statement"]["cash"]
    assert run(q)["data"]["theme_stress"]["nav_loss_pct"] is None
    with pytest.raises(ValueError):
        render_brief(run(q))


def test_feedback_recheck_and_isolation(case, tmp_path, monkeypatch):
    obj, db, dates, run = case
    with pytest.raises(ValueError):
        fb.recall(tmp_path, run())
    from tradingagents.local_research.identity import digest, encoded, identify

    p = route(CODES[0], "20261215")
    p.update(status="OK", sources=[dict(known_at="2026-12-15T15:10:00+08:00")], data={"price": {"close": 10}})
    p["vintage"] = {"source_versions_sha256": digest(encoded([p["sources"], p["data"]]))}
    monkeypatch.setattr(fb, "stamp", lambda: "2026-12-15T23:59:59+08:00")
    key = fb.register(tmp_path, p, D, 1, "private rationale", "if benchmark wins")
    assert fb.recall(tmp_path, p) == []
    with pytest.raises(ValueError):
        fb.settle(tmp_path, key, CUT)
    db.execute("alter table raw_daily add column open real")
    db.execute("update raw_daily set open=10.2")
    db.commit()
    monkeypatch.setattr(fb, "stamp", lambda: CUT)
    id2 = fb.settle(tmp_path, key, CUT)
    later = dict(p, task="next", as_of=CUT, trade_date=D)
    later["task_id"] = identify(later)
    records = fb.recall(tmp_path, later)
    assert (
        len(records) == 1 and "private rationale" not in str(records) and not records[0]["direction_correct"]
    )
    path = tmp_path / "review" / (id2 + ".json")
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError):
        fb.recall(tmp_path, later)


def test_review_rejects_time_overlap_and_rewritten_values():
    import datetime as dt
    import math
    from statistics import fmean, linear_regression

    from tradingagents.local_research.critic import SPEC, audit, samples
    from tradingagents.local_research.identity import digest, encoded

    d = dt.date(2026, 8, 3)
    q = []
    while d <= dt.date(2026, 12, 16):
        if d.weekday() < 5:
            q.append(
                dict(
                    date=d.strftime("%Y%m%d"),
                    observed=str(d) + "T17:00:00+08:00",
                    open=10,
                    close=10 + math.sin(len(q)) * 0.12,
                    pre_close=10,
                )
            )
        d += dt.timedelta(days=1)
    obs = dict(as_of=CUT, symbol="600183.SH", quotes=q, calendar=[r["date"] for r in q])
    tr, te, skipped = samples(obs)
    assert max(x[1] for x in tr) < min(x[0] for x in te) and any(x[1] == "purged label" for x in skipped)
    xs, ys = zip(*[(z[2], z[3]) for z in tr])
    slope = linear_regression(xs, ys).slope * len(tr) / (len(tr) + 1)
    p = [[a, b, y, fmean(ys) + slope * (x - fmean(xs))] for a, b, x, y in te]
    loss = lambda f: math.sqrt(fmean((r[2] - f(r)) ** 2 for r in p))
    m = dict(
        design=SPEC,
        input_digest=digest(encoded(obs)),
        train_n=len(tr),
        test_n=len(te),
        first_test=te[0][0],
        last_label=te[-1][1],
        last_train_label=tr[-1][1],
        rmse=loss(lambda r: r[3]),
        baseline_rmse=loss(lambda r: 0),
        mean_baseline_rmse=loss(lambda r: fmean(ys)),
        mae=fmean(abs(r[2] - r[3]) for r in p),
    )
    assert audit(obs, m, p)["test_n"] == len(p)
    with pytest.raises(ValueError):
        audit(obs, dict(m, last_train_label=te[0][0]), p)
    with pytest.raises(ValueError):
        audit(obs, dict(m, rmse=1), p)
    p[-1][-1] += 0.002
    with pytest.raises(ValueError):
        audit(obs, m, p)
    q[0]["observed"] = "2026-12-18T10:00:00+08:00"
    with pytest.raises(ValueError):
        samples(obs)


def test_option_intent_and_disagreement(data):
    q = "铜库存增加、现货升水扩大，未来方向和波动率如何理解？"
    plain = research(q, CUT, trade_date=D)
    overlay = research(q + " 同时看IV", CUT, trade_date=D)
    assert plain["modules"] == ["commodity"] and overlay["modules"] == ["commodity", "options"]
    assert plain["data"]["contrast"] == overlay["data"]["contrast"]
    assert plain["status"] == "LIMITED" and "NO_VALIDATED_FORWARD_FORECAST" in plain["limits"]
    assert "BASIS_CHANGE_NEEDS_PRIOR_MATCH" in plain["limits"]


def test_holder_does_not_use_portfolio_and_rejects_late_rows(data):
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(data / "TUSHARE")) as db:
        db.executescript("""create table v_cst_raw_top10_holders(ts_code,ann_date,end_date,holder_name,hold_amount,hold_ratio,hold_float_ratio,_ingested_at_cst);
        insert into v_cst_raw_top10_holders values('600183.SH','20261016','20260930','visible',50,1,1,'2026-10-16T18:00:00+08:00'),('600183.SH','20261216','20261215','late',55,1,1,'2026-12-17T15:00:00+08:00');""")
    p = research("生益科技股东持仓", CUT, trade_date=D)
    assert p["modules"] == ["equity"]
    assert (
        p["data"]["holders"]["rows"][0]["holder_name"] == "visible" and "PARTIAL_HOLDER_LIST" in p["limits"]
    )


def test_expired_and_other_symbol_experiment_rejected(tmp_path, monkeypatch):
    import json

    from tradingagents.local_research import critic

    for f, body in [
        ("observations", {"as_of": CUT}),
        ("evidence", {"reviewed_at": "2026-12-17T12:00:00+08:00"}),
        ("metrics", {}),
        ("predictions", []),
    ]:
        (tmp_path / (f + ".json")).write_text(json.dumps(body))
    monkeypatch.setattr(critic, "snapshot", lambda t: {"version": "different"})
    for symbol, at in [("002384.SZ", "20261217"), ("600183.SH", CUT)]:
        p = dict(route(symbol, at, trade_date=D), status="OK")
        with pytest.raises(ValueError, match="scope or time"):
            critic.attach(tmp_path, p)
    with pytest.raises(ValueError, match="source version changed"):
        critic.attach(tmp_path, dict(route("600183.SH", "20261217", trade_date=D), status="OK"))


def test_mismatched_input_and_private_feedback(case, tmp_path):
    from tradingagents.local_research.identity import digest, encoded

    obj, db, dates, run = case
    p = route("600183.SH", "20261215")
    p.update(status="OK", data={"price": {"close": 10}}, sources=[dict(known_at="2026-12-15T19:10:00+08:00")])
    p["vintage"] = {"source_versions_sha256": digest(encoded([p["sources"], p["data"]]))}
    p["data"]["price"]["close"] = 11
    with pytest.raises(ValueError, match="evidence changed"):
        fb.recall(tmp_path, p)
    with pytest.raises(ValueError):
        fb.register(tmp_path, run(), D, 2.0, "x", "y")
    assert not (tmp_path / "forecast").exists()


def test_scoped_forecast_must_not_cross_time_or_symbol(case, tmp_path, monkeypatch):
    from tradingagents.local_research.identity import digest, encoded

    obj, db, dates, run = case

    def packet(code, time, task):
        p = route(code, time, task=task)
        p.update(
            status="OK", data={"price": {"close": 10}}, sources=[dict(known_at="2026-12-15T19:00:00+08:00")]
        )
        p["vintage"] = {"source_versions_sha256": digest(encoded([p["sources"], p["data"]]))}
        return p

    monkeypatch.setattr(fb, "stamp", lambda: "2026-12-15T23:59:59+08:00")
    p = packet(CODES[0], "20261215", "a")
    k = fb.register(tmp_path, p, D, 1.0, "not shared", "not shared")
    db.execute("alter table raw_daily add column open real")
    db.execute("update raw_daily set open=10.2")
    db.commit()
    monkeypatch.setattr(fb, "stamp", lambda: CUT)
    fb.settle(tmp_path, k, CUT)
    assert fb.recall(tmp_path, packet(CODES[0], "2026-12-17T10:29:59+08:00", "b")) == []
    assert fb.recall(tmp_path, packet(CODES[2], CUT, "b")) == []
    assert len(fb.recall(tmp_path, packet(CODES[0], CUT, "b"))) == 1
    db.execute("update raw_daily set open=10.3")
    db.commit()
    with pytest.raises(ValueError):
        fb.recall(tmp_path, packet(CODES[0], CUT, "b"))
