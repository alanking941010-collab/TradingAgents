"""Opt-in projections. No credentials, remote calls or free-form prompts."""

import csv
import hashlib
import json
import math
from contextlib import closing
from pathlib import Path

from .request import STOCK
from .store import _connect, _ts


def render_brief(packet):
    if (
        "snapshot_digest" in packet
        or "local_state" in packet
        or packet["status"] == "NEEDS_INPUT"
        or not packet["sources"]
        or "portfolio" in packet["modules"]
    ):
        raise ValueError("no shareable market observations")
    # Do not put arbitrary prompts, account information or DB paths in a brief.
    fields = ("symbol", "modules", "trade_date", "as_of", "status", "limits", "sources", "data", "skills")
    return (
        "只依据以下本地公开市场数据，先核日期、限制和单位；不得将过期值称为当前值，不调用外部数据：\n"
        + json.dumps(
            {k: packet[k] for k in (*fields, "calculations") if k in packet},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    )


def export_panel(req, folder, window=60):
    """A-share historical EOD example, for adapter verification only, not a trading backtest."""
    if (
        "snapshot_digest" in req
        or "local_state" in req
        or req["modules"] != ["equity"]
        or not STOCK.fullmatch(req["symbol"])
        or not 2 <= window <= 252
    ):
        raise ValueError("only a bounded public A-share price slice is enabled")
    with closing(_connect("TUSHARE")) as db:
        rows = _ts(db, req, "daily", "close,pre_close", req["symbol"], window)
    if len(rows) < 2:
        raise ValueError("not enough as-of quotes")
    rows.reverse()
    if len({r["trade_date"] for r in rows}) != len(rows):
        raise ValueError("ambiguous dates")
    if any(
        not all(
            isinstance(r[k], (int, float)) and math.isfinite(r[k]) and r[k] > 0
            for k in ("pre_close", "close")
        )
        for r in rows
    ):
        raise ValueError("incomplete prices")
    dest = Path(folder)
    dest.mkdir(parents=True, exist_ok=False)
    data = dest / "observations.csv"
    with data.open("x", encoding="utf8", newline="") as f:
        out = csv.writer(f)
        out.writerow(["date", "symbol", "close", "pre_close", "return_1d", "observed_at_cst"])
        for r in rows:
            out.writerow(
                [
                    r["trade_date"],
                    r["ts_code"],
                    r["close"],
                    r["pre_close"],
                    r["close"] / r["pre_close"] - 1,
                    r["known_at"],
                ]
            )
    manifest = dict(
        as_of=req["as_of"],
        requested=req["trade_date"],
        asset=req["symbol"],
        source=rows[0]["source"],
        rows=len(rows),
        first=rows[0]["trade_date"],
        last=rows[-1]["trade_date"],
        sha256=hashlib.sha256(data.read_bytes()).hexdigest(),
        use="snapshot inspection only; no row-level vintage guarantee",
    )
    config = {
        "data_path": "/input/observations.csv",
        "description": "Single A-share EOD observations; close/pre_close-1. CST observed_at is ingestion, not original release. No trading inference.",
        "target": "Check coverage only. Do not fit or predict.",
        "domain": "time_series",
        "pipeline": {
            "phases": ["phase1"],
            "phase3": {
                "executor": "local",
                "gpu_ids": [],
                "cpu_enabled": True,
                "worker_count": 1,
                "max_experiments": 1,
            },
        },
    }
    for name, v in [("manifest", manifest), ("task", config)]:
        with (dest / (name + ".json")).open("x", encoding="utf8") as f:
            json.dump(v, f, ensure_ascii=False, indent=2)
    return manifest
