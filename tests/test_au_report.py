from copy import deepcopy
from pathlib import Path

import pytest

from tradingagents.local_research import evidence, feedback, reporting, review_report
from tradingagents.local_research.gold_report import fit_rows, validate_book


@pytest.mark.parametrize("broken", ["status", "task", "day", "month", "version", "cutoff", "tamper"])
def test_gold_replay_refusal(tmp_path, monkeypatch, broken):
    q = "黄金实际利率与美元"
    args = dict(symbol="AU2701", day="20261218", cut="2026-12-19T07:15:31+08:00", task="check", question=q)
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
        args["symbol"] = "AU2702"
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


def test_au_blocks_account_and_mixed_reports(tmp_path):
    for items, account in [(["review:AU2701", "commodity:AU"], None), (["review:AU2701"], Path("private"))]:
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
                review_question="黄金",
            )


def test_recompute_book():
    v = dict(
        strike=792,
        grams_per_lot=1000,
        lots_per_leg=10,
        option_per_side=15,
        future_per_side=75,
        turnover=0,
        fees=600,
        option=0,
        futures=0,
        buyer_net=-600,
        seller_net=-600,
    )
    for i, d in enumerate((11, 14, 15, 16, 17, 18)):
        v.update(
            {
                f"day_{i}": 20261200 + d,
                f"hedge_{i}": 0,
                f"future_{i}": 790,
                f"premium_{i}": 3,
                f"gross_{i}": 0,
            }
        )
    assert validate_book(v, "20261218") == (-600, -600)
    for key in ("fees", "day_5", "hedge_5", "grams_per_lot", "gross_1", "premium_3", "seller_net"):
        with pytest.raises(ValueError):
            validate_book(dict(v, **{key: 19}), "20261218")
    assert fit_rows(None)[0][1] == "未取得"
