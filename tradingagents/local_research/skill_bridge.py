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

from .store import _connect, _ts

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
    data = p["data"]
    fin = data["financials"]
    val = data["valuation"]
    growth = fin["ytd"]["parent_profit"]["yoy_pct"]
    pe = val.get("pe_ttm")
    if val["trade_date"] != p["trade_date"] or any(
        x[2] > val["trade_date"] for x in data["statement_versions"]["rows"]
    ):
        raise ValueError("financials published after price")
    peg = m.peg(pe, growth) if pe and pe > 0 and growth and growth > 0 else None
    annual = fin["annual_parent_profit"]
    cap = val.get("market_cap_cny")
    smooth = None
    if (
        cap
        and len(annual) >= 3
        and all(int(a["year"]) - int(b["year"]) == 1 for a, b in zip(annual, annual[1:]))
    ):
        smooth = m.cape(cap, [row["amount"] for row in annual])
    if peg is None and not smooth:
        raise ValueError("no meaningful valuation proxy")
    return dict(
        method="peg+cape" if smooth and peg else "cape" if smooth else "peg",
        period=fin["period"],
        prior=fin["prior"],
        ytd_net_profit_growth_pct=growth,
        historic_peg_proxy=peg,
        smoothed_pe=smooth,
        known_at=max(data["statement_versions"]["known_at"], val["known_at"]),
        interpretation="Historical YTD growth; simple annual profit average, not inflation adjusted or a price target",
    )


def _commodity(p, m):
    import pandas as pd

    f = p["data"]["future"]
    with closing(_connect("TUSHARE")) as db:
        rows = _ts(db, p, "fut_daily", "oi", f["ts_code"], 60)
    if (
        f["trade_date"] != p["trade_date"]
        or len(rows) < 10
        or rows[0]["trade_date"] != f["trade_date"]
        or rows[0]["oi"] != f["oi"]
    ):
        raise ValueError("not aligned")
    if len({r["trade_date"] for r in rows}) != len(rows):
        raise ValueError("duplicate contract dates")
    hist = pd.Series(
        [r["oi"] for r in rows if r["oi"] is not None and math.isfinite(r["oi"]) and r["oi"] > 0], dtype=float
    )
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
        or v["trade_date"] != p["trade_date"]
        or v.get("leg_basis") != "close"
        or not v.get("legs_verified")
        or not v.get("verification", {}).get("verified")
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
