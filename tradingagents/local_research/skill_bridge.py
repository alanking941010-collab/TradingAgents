"""Optional local, allow-listed skill computations; no provider connection."""

import hashlib
import importlib.util
import math
import os
import sqlite3
import sys
from contextlib import closing
from functools import lru_cache
from pathlib import Path

from .store import _connect, _select, _ts

SCRIPTS = {
    "a-share-fundamental-valuation": "finance/a-share-fundamental-valuation/scripts/valuation_toolkit.py",
    "commodity-crowding-analysis": "finance/commodity-crowding-analysis/scripts/crowding_monitor.py",
    "options-analytics-core": "research/options-analytics-core/scripts/options_engine/models.py",
}


@lru_cache(maxsize=3)
def _load(skill):
    root = Path(
        os.environ.get(
            "TA_LOCAL_SKILL_ROOT",
            Path.home() / "AppData/Local/hermes/skills"
            if os.name == "nt"
            else "/mnt/c/Users/17157/AppData/Local/hermes/skills",
        )
    ).resolve()
    path = (root / SCRIPTS[skill]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise FileNotFoundError(skill)
    name = "_ta4a_" + skill.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(skill)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    before = sys.path[:]
    try:
        sys.path.insert(0, str(path.parent))
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = before
    return mod, hashlib.sha256(path.read_bytes()).hexdigest()


def _equity(p, m):
    # Trailing same-period YTD growth is historical, not a forward earnings forecast.
    inc = p["data"]["income"]
    val = p["data"]["valuation"]
    q = inc["end_date"]
    prior = str(int(q[:4]) - 1) + q[4:]
    with closing(_connect("TUSHARE")) as db:
        rows = _select(
            db,
            "raw_income",
            "end_date,n_income_attr_p,coalesce(nullif(f_ann_date,''),ann_date) AS released",
            "ts_code=? AND report_type='1' AND end_date=? AND coalesce(nullif(f_ann_date,''),ann_date)<=? AND length(coalesce(nullif(f_ann_date,''),ann_date))=8 AND (ann_date IS NULL OR ann_date<=?)",
            (p["symbol"], prior, p["trade_date"], p["trade_date"]),
            "released DESC,update_flag DESC,known_at DESC",
            p,
        )
    if (
        not rows
        or not rows[0]["n_income_attr_p"]
        or rows[0]["n_income_attr_p"] <= 0
        or not val["pe_ttm"]
        or val["pe_ttm"] <= 0
    ):
        raise ValueError("PEG not meaningful")
    growth = 100 * (inc["n_income_attr_p"] / rows[0]["n_income_attr_p"] - 1)
    return {
        "method": "peg",
        "period": q,
        "prior": prior,
        "ytd_net_profit_growth_pct": growth,
        "historic_peg_proxy": m.peg(val["pe_ttm"], growth),
        "known_at": rows[0]["known_at"],
        "interpretation": "historical YTD growth only; not forward PEG or a fair price",
    }


def _commodity(p, m):
    import pandas as pd

    f = p["data"]["future"]
    with closing(_connect("TUSHARE")) as db:
        rows = _ts(db, p, "fut_daily", "oi", f["ts_code"], 60)
    if len(rows) < 10 or rows[0]["trade_date"] != f["trade_date"] or rows[0]["oi"] != f["oi"]:
        raise ValueError("not aligned")
    hist = pd.Series([r["oi"] for r in rows], dtype=float).dropna()
    if len(hist) < 10:
        raise ValueError("short history")
    return {
        "method": "pct_rank",
        "contract": f["ts_code"],
        "observations": len(hist),
        "from": rows[-1]["trade_date"],
        "through": f["trade_date"],
        "known_at": max(t["known_at"] for t in rows),
        "oi_percentile": m.pct_rank(hist, float(f["oi"])),
        "interpretation": "same contract OI only; expiry effects remain, not a full crowding score",
    }


def _options(p, m):
    v = p["data"]["volatility"]
    if (
        any(k in p["limits"] for k in ("UNALIGNED_CONTRACT_OR_DAY", "FORWARD_CLOSE_MISMATCH"))
        or v.get("leg_basis") != "close"
        or not v.get("legs_verified")
    ):
        raise ValueError("unverified contract/basis")
    F = v["forward"]
    vol = v["atm_iv"]
    t = v["term_trading_days"] / 252
    r = 0.015
    px = m.black76_price(F, F, t, r, vol, "C")
    iv = m.implied_volatility(px, F, F, t, r, "C")
    if isinstance(iv, tuple):
        iv = iv[0]
    if not math.isclose(iv, vol, abs_tol=1e-5):
        raise ValueError("IV mismatch")
    return {
        "method": "black76_price+implied_volatility",
        "strike": F,
        "T": t,
        "rf_assumption": r,
        "theoretical_atm_call_points": px,
        "iv_roundtrip": iv,
        "interpretation": "model parity check at strike=forward; not a listed quote or backtest",
    }


def enrich(packet):
    p: dict = dict(packet, limits=list(packet["limits"]), calculations={})
    if p["status"] == "NEEDS_INPUT":
        return p
    for skill, fn in zip(SCRIPTS, (_equity, _commodity, _options)):
        if skill not in p["skills"]:
            continue
        try:
            m, h = _load(skill)
            v = fn(p, m)
            p["calculations"][skill] = dict(v, script_sha256=h)
        except (
            KeyError,
            ArithmeticError,
            TypeError,
            ValueError,
            ImportError,
            OSError,
            RuntimeError,
            sqlite3.Error,
        ) as exc:
            p["status"] = "LIMITED"
            p["limits"].append(skill + ":" + type(exc).__name__)
    return p
