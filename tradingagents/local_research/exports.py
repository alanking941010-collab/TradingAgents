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
        any(k in packet for k in ("forecast_ref", "reviewed_experience", "review_ref", "reviewed_experiment"))
        or "snapshot_digest" in packet
        or "local_state" in packet
        or packet["status"] == "NEEDS_INPUT"
        or not packet["sources"]
        or "portfolio" in packet["modules"]
    ):
        raise ValueError("no shareable market observations")

    # Never forward a diagnostic-only estimate to a downstream model.
    def safe(row):
        if isinstance(row, list):
            return [safe(x) for x in row]
        if not isinstance(row, dict):
            return row
        return {
            k: safe(v)
            for k, v in row.items()
            if k != "volatility"
            or (isinstance(v, dict) and v.get("legs_verified") and v.get("verification", {}).get("verified"))
        }

    packet = dict(packet, data=safe(packet["data"]))
    # Do not put arbitrary prompts, account information or DB paths in a brief.
    fields = (
        "symbol",
        "modules",
        "trade_date",
        "as_of",
        "status",
        "limits",
        "sources",
        "data",
        "skills",
        "iv_mode",
        "iv_checked_at",
    )
    return (
        "只依据以下本地公开市场数据，先核日期、限制和单位；不得将过期值称为当前值，不调用外部数据：\n"
        + json.dumps(
            {k: packet[k] for k in (*fields, "calculations") if k in packet},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    )


def export_panel(req, folder, window=60, *, purpose="inspection", decision_time="15:00:00"):
    """A-share historical EOD example, for adapter verification only, not a trading backtest."""
    if (
        "snapshot_digest" in req
        or "local_state" in req
        or req["modules"] != ["equity"]
        or not STOCK.fullmatch(req["symbol"])
        or not 2 <= window <= 252
    ):
        raise ValueError("only a bounded public A-share price slice is enabled")
    from datetime import time

    if req.get("relation") or any(
        k in req for k in ("reviewed_experience", "forecast_ref", "reviewed_experiment")
    ):
        raise ValueError("single asset snapshots only")
    if purpose not in ("inspection", "point_in_time") or time.fromisoformat(decision_time).tzinfo is not None:
        raise ValueError("invalid export policy")
    decision_time = time.fromisoformat(decision_time).isoformat(timespec="seconds")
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

    def deadline(row):
        day = row["trade_date"]
        return f"{day[:4]}-{day[4:6]}-{day[6:]}T{decision_time}+08:00"

    rejected = [x["trade_date"] for x in rows if x["known_at"] > deadline(x) or deadline(x) > req["as_of"]]
    if purpose == "point_in_time" and (
        rejected or len(rows) != window or rows[-1]["trade_date"] != req["trade_date"]
    ):
        raise ValueError(
            f"PIT_WINDOW_REJECTED: {len(rejected)} unavailable by decision time; {len(rows)}/{window} rows"
        )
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
        purpose=purpose,
        decision_time_cst=decision_time,
        late_rows=len(rejected),
        requested_rows=window,
        point_in_time_verified=purpose == "point_in_time",
        use="row visibility verified; no label/trade approval"
        if purpose == "point_in_time"
        else "inspection only; do not fit or predict",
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
