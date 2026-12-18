"""Report boundaries use example inputs only, without live data or a model."""

from copy import deepcopy

import pytest

from tradingagents.local_research import reporting as reports
from tradingagents.local_research.identity import digest, encoded, identify
from tradingagents.local_research.request import route

TIME = "2026-12-18T19:00:00+08:00"
DAY = "20261216"


def packet():
    p = route("513310.SH 折溢价", TIME, trade_date=DAY)
    p.update(data={}, sources=[], limits=[], status="OK")
    for key, row in [("price", dict(close=3.0, trade_date=DAY)), ("nav", dict(nav_date=DAY, unit_nav=2.5))]:
        p["data"][key] = dict(row, source="test_" + key, known_at=TIME, ts_code=p["symbol"])
        p["sources"].append(dict(field=key, source="test_" + key, known_at=TIME))
    p["data"]["premium_pct"] = 20.0
    return seal(p)


def seal(p):
    p["vintage"] = {"source_versions_sha256": digest(encoded([p["sources"], p["data"]]))}
    return p


def test_same_day_and_lagged_nav():
    p = packet()
    model = reports.compose([p])
    assert "20.00%" in reports.markdown(model)
    p["data"]["nav"]["nav_date"] = "20261215"
    text = reports.markdown(reports.compose([seal(p)]))
    assert "20.00%" not in text and "缺少同日净值" in text


@pytest.mark.parametrize("corruption", ["vintage", "task", "late", "source", "private", "pair", "duplicate"])
def test_reject_untrustworthy_public_inputs(corruption):
    p = packet()
    if corruption == "vintage":
        p["data"]["price"]["close"] = 9
    if corruption == "task":
        p["symbol"] = "510300.SH"
    if corruption == "late":
        p["sources"][0]["known_at"] = p["data"]["price"]["known_at"] = "2026-12-18T19:00:01+08:00"
        seal(p)
    if corruption == "source":
        p["sources"].pop()
        seal(p)
    if corruption == "private":
        p["snapshot_digest"] = "sensitive"
        p["task_id"] = identify(p)
    if corruption == "pair":
        p["data"]["nav"]["ts_code"] = "510300.SH"
        seal(p)
    with pytest.raises(ValueError):
        reports.compose([p, p] if corruption == "duplicate" else [p])


def test_asof_mismatch():
    a = packet()
    b = deepcopy(a)
    b["as_of"] = "2026-12-18T20:00:00+08:00"
    b["task_id"] = identify(b)
    with pytest.raises(ValueError):
        reports.compose([a, b])


def test_reject_private_archive_before_loading_data(tmp_path):
    with pytest.raises(ValueError):
        reports.generate(
            ["portfolio"],
            DAY,
            TIME,
            tmp_path,
            account=tmp_path / "missing",
            ov_script=tmp_path / "never_run.py",
        )
    assert not list(tmp_path.iterdir())


def test_hides_bad_iv_and_checks_basis():
    p = route("CU2701 IV", TIME, trade_date=DAY, iv_mode="review")
    p.update(
        iv_basis="both", iv_version="a" * 64, status="LIMITED", sources=[], data={}, limits=["CLOSE: THIN"]
    )
    p["task_id"] = identify(p)
    for tag in ["close", "settle"]:
        key = "archived_iv_" + tag
        src = "shfe_iv_history." + tag
        p["sources"].append(dict(field=key, source=src, known_at=TIME))
        p["data"][key] = dict(
            source=src,
            known_at=TIME,
            trade_date=DAY,
            version=p["iv_version"],
            contract="CU2701",
            expiry="20261225",
            term_trading_days=7,
            leg_basis=tag,
            verified=tag == "settle",
            atm_iv=0.88 if tag == "close" else 0.29,
            leg_count=3,
            forward=90100,
            reason_codes=["THIN"] if tag == "close" else [],
            usable_for_execution=False,
        )
    text = reports.markdown(reports.compose([seal(p)]))
    assert "88.00" not in text and "29.00" in text and "THIN" in text
    p["data"]["archived_iv_settle"]["leg_basis"] = "close"
    with pytest.raises(ValueError):
        reports.compose([seal(p)])


def test_reconcile_and_private_separation():
    p = route("我的组合集中度", TIME, trade_date=DAY)
    p.update(
        status="LIMITED",
        snapshot_digest="a" * 64,
        limits=[],
        sources=[dict(field="positions", source="local_account", known_at=TIME)],
        data=dict(
            positions_asof="20260921",
            positions=[dict(market_value=100)],
            valuation=dict(
                trade_date=DAY, market_value=100, top1_weight=1, top3_weight=1, hhi=1, net_assets=928244
            ),
            credit_reconciliation=dict(status="INCOMPLETE"),
        ),
    )
    p["task_id"] = identify(p)
    with pytest.raises(ValueError):
        reports.compose([packet(), p])
    obj = reports.compose([p], private=True)
    text = reports.markdown(obj)
    assert "928244" not in text and "2026-09-21" in text and "仅限本机" in text
    p["data"]["valuation"]["market_value"] = 101
    with pytest.raises(ValueError):
        reports.compose([p], private=True)


def test_report_artifact_tampering(tmp_path):
    m = reports.compose([packet()])
    out = reports.save(m, [packet()], tmp_path, writer=lambda obj, path: path.write_bytes(b"offline fixture"))
    reports.verify(out)
    (out / "report.md").write_text("overwritten")
    with pytest.raises(ValueError):
        reports.verify(out)
