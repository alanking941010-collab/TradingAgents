from copy import deepcopy
from pathlib import Path

import pytest

from tradingagents.local_research import evidence, feedback, reporting, review_report
from tradingagents.local_research.aluminum_report import check_book, distinct_quote
from tradingagents.local_research.panel_ledger import ledger


@pytest.mark.parametrize("broken", ["status", "task", "day", "month", "version", "cutoff", "tamper"])
def test_aluminum_replay_refusal(tmp_path, monkeypatch, broken):
    q = "沪铝产业链"
    args = dict(symbol="AL2701", day="20261218", cut="2026-12-19T07:15:31+08:00", task="check", question=q)
    req = evidence.public_request(
        q, args["cut"], trade_date=args["day"], symbol=args["symbol"], task=args["task"], iv_mode="review"
    )
    p = dict(task_id=req["task_id"], packet_id="one")
    rec = dict(kind="decision", task_id=req["task_id"], packet=deepcopy(p), status="REVIEWED")
    if broken == "status":
        rec["status"] = "FAILED"
    key = feedback.write(tmp_path, rec)
    if broken == "version":
        p["packet_id"] = "two"
    if broken == "month":
        args["symbol"] = "AL2702"
    if broken == "task":
        args["task"] = "other"
    if broken == "day":
        args["day"] = "20261217"
    if broken == "cutoff":
        args["cut"] = "2026-12-19T07:15:30+08:00"
    if broken == "tamper":
        file = tmp_path / "decision" / (key + ".json")
        file.write_bytes(file.read_bytes() + b" ")
    monkeypatch.setattr(evidence, "prepare", lambda *a, **kw: p)
    with pytest.raises(ValueError):
        review_report.load_review(root=tmp_path, key=key, **args)


def test_al_blocks_account_and_mixed_reports(tmp_path):
    for items, account in [(["review:AL2701", "commodity:AL"], None), (["review:AL2701"], Path("private"))]:
        with pytest.raises(ValueError, match="standalone"):
            reporting.generate(
                items,
                "20261218",
                "2026-12-19T07:15:31+08:00",
                tmp_path,
                account=account,
                review_root=tmp_path,
                review_ref="0" * 64,
                review_task="study",
                review_question="沪铝",
            )


@pytest.mark.parametrize("basis", ["close", "settle"])
def test_aluminum_ledger_uses_tonnes_and_separate_marks(basis):
    at = "2026-12-19T05:00:00+08:00"
    days = [
        dict(trade_date=f"202612{d:02}", ts_code="AL2701.SHF", close=800, settle=800, vol=1, known_at=at)
        for d in (11, 14, 15, 16, 17, 18)
    ]
    quotes = [
        dict(
            day=x["trade_date"],
            q_at=at,
            c_at=at,
            repair=None,
            symbol="AL2701",
            code="AL2701" + side + "800.SHF",
            expiry="20261225",
            mult=5,
            side=side,
            k=800,
            vol=5,
            close=10 + i,
            settle=16 - i,
        )
        for i, x in enumerate(days)
        for side in "CP"
    ]

    def calculate():
        return ledger(days, quotes, "20261225", 5, at, "AL2701", basis)[0]

    x = calculate()
    assert x["tonnes_per_lot"] == 5 and "kg_per_lot" not in x
    assert x["option"] == (500 if basis == "close" else -500)
    assert x["fees"] == 600 + 75 * x["turnover"] and x["hedge_5"] == 0
    assert x["buyer_net"] + x["seller_net"] == -2 * x["fees"]
    quotes[0]["mult"] = 15
    with pytest.raises(ValueError):
        calculate()
    dates, pos = check_book(x, "20261218")
    assert len(dates) == 6 and pos[-1] == 0
    for key in ("tonnes_per_lot", "premium_1", "buyer_net", "turnover", "gross_2", "hedge_5"):
        with pytest.raises(ValueError):
            check_book(dict(x, **{key: x[key] + 1}), "20261218")


def test_do_not_repeat_a_shared_observation_as_separate_discretionary_views():
    shared = "电价情景不能证明实际利润。"
    other = "收盘隐波低于同窗日频波动。"
    op = dict(reason=shared + other, falsifier="若补足成本则重估。")
    assert distinct_quote(op, set()) == shared
    assert distinct_quote(op, {shared}) == other
    assert distinct_quote(op, {shared, other}) == "复核条件：" + op["falsifier"]
