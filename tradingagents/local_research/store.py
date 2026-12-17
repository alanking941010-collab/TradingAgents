"""Bounded queries against approved stores. Do not derive a historical record from current data."""

import datetime as dt
import json
import math
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .request import CST, STOCK, route

DB = {
    "TUSHARE": "data/tushare/tushare.db",
    "METALS": "projects/free-cme-lme-data-v1/data/metals_data.db",
    "SHFE_OPTIONS": "projects/shfe-options-db-v1/data/shfe_options.db",
}
FIELDS = {
    "income": "revenue,n_income_attr_p",
    "balancesheet": "total_assets,total_liab",
    "cashflow": "n_cashflow_act",
}


def _connect(name):
    root = Path("E:/star") if os.name == "nt" else Path("/mnt/e/star")
    p = Path(os.environ.get("TRADINGAGENTS_" + name + "_DB", root / DB[name])).resolve()
    if not p.is_file():
        raise FileNotFoundError(name)
    db = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return db


def _src(db, name):
    # Only fixed table names enter SQL. raw_fund_nav has no CST view; Tushare timestamps are CST.
    if name not in {"raw_" + k for k in FIELDS} | {
        "raw_daily_basic",
        "raw_daily",
        "raw_fund_daily",
        "raw_fund_nav",
        "raw_fut_mapping",
        "raw_fut_daily",
    }:
        raise ValueError("not allowed")
    if db.execute("select 1 from sqlite_master where name=?", ("v_cst_" + name,)).fetchone():
        return "v_cst_" + name, "_ingested_at_cst"
    return name, "_ingested_at"


def _stamp(raw):
    if not isinstance(raw, str) or len(raw.strip()) < 16:
        return None
    try:
        t = dt.datetime.fromisoformat(raw)
        if t.tzinfo is None:
            t = t.replace(tzinfo=CST)
        return t.astimezone(CST).isoformat(timespec="seconds")
    except (ValueError, TypeError):
        return None


def _select(db, name, cols, where, params, order, request, *, stamp=None, limit=1):
    if stamp is None:
        table, stamp = _src(db, name)
    else:
        table = name
    db.create_function("available_cst", 1, _stamp, deterministic=True)
    query = (
        f"SELECT {cols},available_cst({stamp}) AS known_at FROM {table} WHERE {where} "
        f"AND available_cst({stamp})<=? ORDER BY {order} LIMIT ?"
    )
    return [dict(row, source=table) for row in db.execute(query, (*params, request["as_of"], limit))]


def _ts(db, req, table, cols, code, n=1):
    return _select(
        db,
        "raw_" + table,
        "ts_code,trade_date," + cols,
        "ts_code=? AND trade_date<=?",
        (code, req["trade_date"]),
        "trade_date DESC, known_at DESC",
        req,
        limit=n,
    )


def _one(rows):
    return rows[0] if rows else None


def _statement(db, req, k, annual=False):
    release = "coalesce(nullif(f_ann_date,''),ann_date)"
    return _one(
        _select(
            db,
            "raw_" + k,
            "ts_code,end_date,update_flag," + release + " AS released," + FIELDS[k],
            "ts_code=? AND report_type='1' AND end_date<=? AND "
            + release
            + "<=? AND length("
            + release
            + ")=8 AND (ann_date IS NULL OR ann_date<=?)"
            + (" AND substr(end_date,5)='1231'" if annual else ""),
            (req["symbol"], req["trade_date"], req["trade_date"], req["trade_date"]),
            "end_date DESC,released DESC,update_flag DESC,known_at DESC",
            req,
        )
    )


def statements(code, as_of, only=None, annual=False):
    if not as_of:
        return "AS_OF_REQUIRED"
    try:
        req = route("", as_of, symbol=code)
        if req["modules"] != ["equity"] or not STOCK.fullmatch(req["symbol"]):
            return "UNSUPPORTED_STATEMENT_ASSET"
        with closing(_connect("TUSHARE")) as db:
            out = {k: _statement(db, req, k, annual) for k in ([only] if only else FIELDS)}
        return json.dumps(
            {"as_of": req["as_of"], "statements": out, "status": "OK" if all(out.values()) else "LIMITED"},
            ensure_ascii=False,
            allow_nan=False,
        )
    except (OSError, sqlite3.Error, ValueError):
        return "LIMITED: no admissible statements"


def _stock(db, req, save):
    s = req["symbol"]
    save("price", _one(_ts(db, req, "daily", "close", s)))
    save("valuation", _one(_ts(db, req, "daily_basic", "close,pe_ttm,pb", s)))
    for k in FIELDS:
        save(k, _statement(db, req, k))


def _fund(db, req, save):
    s = req["symbol"]
    p = _one(_ts(db, req, "fund_daily", "close", s))
    save("price", p)
    n = _one(
        _select(
            db,
            "raw_fund_nav",
            "ts_code,nav_date,ann_date,unit_nav,update_flag",
            "ts_code=? AND nav_date<=? AND length(ann_date)=8 AND ann_date<=? AND unit_nav>0",
            (s, req["trade_date"], req["as_of"][:10].replace("-", "")),
            "nav_date DESC,ann_date DESC,update_flag DESC,known_at DESC",
            req,
        )
    )
    save("nav", n)
    if p and n and p["trade_date"] == n["nav_date"] == req["trade_date"] and p["close"] and p["close"] > 0:
        return (p["close"] / n["unit_nav"] - 1) * 100
    return None


def future(db, req, save):
    if req["contract"]:
        save("future", _one(_ts(db, req, "fut_daily", "close,settle,oi,vol", req["contract"])))
        return
    # A daily mapping can arrive earlier than the price. Never splice across days.
    for m in _ts(db, req, "fut_mapping", "mapping_ts_code", req["product"] + ".SHF", 25):
        symbol = m["mapping_ts_code"]
        if not symbol or not re.fullmatch(req["product"] + r"\d{4}\.SHF", symbol):
            continue
        rows = _select(
            db,
            "raw_fut_daily",
            "ts_code,trade_date,close,settle,oi,vol",
            "ts_code=? AND trade_date=? AND close>0",
            (symbol, m["trade_date"]),
            "known_at DESC",
            req,
        )
        if rows:
            save("mapping", m)
            save("future", rows[0])
            return
    save("future", None)


def _commodity(db, req, save):
    save(
        "weekly_stock",
        _one(
            _select(
                db,
                "v_cst_shfe_weekly_stock",
                "report_date,symbol,stock,stock_chg,unit",
                "exchange='SHFE' AND symbol=? AND row_kind='total' AND report_date<=?",
                (req["product"], dt.datetime.strptime(req["trade_date"], "%Y%m%d").date().isoformat()),
                "report_date DESC,known_at DESC",
                req,
                stamp="ingested_at_cst",
            )
        ),
    )


def _options(db, req, save):
    terms = [req["product"], req["trade_date"]]
    cond = "metal=? AND trade_date<=?"
    if req["contract"]:
        cond += " AND underlying_symbol=?"
        terms.append(req["contract"].split(".")[0])
    v = _one(
        _select(
            db,
            "v_cst_iv_rv_spread",
            "trade_date,metal,underlying_symbol,forward,atm_iv,atm_volume,term_trading_days,rv_cc_20d,rv_term,annualization,term_validity",
            cond,
            terms,
            "trade_date DESC,atm_volume DESC",
            req,
            stamp="calc_at_cst",
        )
    )
    if v and (
        v["annualization"] != 252
        or v["term_validity"] != "ok"
        or not v["term_trading_days"]
        or v["term_trading_days"] < 1
        or not v["forward"]
        or v["forward"] <= 0
        or not v["atm_iv"]
        or v["atm_iv"] <= 0
    ):
        v = None
    if v:
        v["basis"] = "futures close; volume-weighted precomputed IV, verify option leg bases separately"
        if v["rv_term"] is not None:
            v["spread_term_vp"] = 100 * (v["atm_iv"] - v["rv_term"])
        v["legs_verified"] = False
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='v_cst_option_daily'").fetchone():
            legs = db.execute(
                """SELECT o.price_basis,o.t_basis,count(*),sum(o.vol),sum(o.iv*o.vol),max(o.iv_calc_at_cst)
                FROM v_cst_option_daily o JOIN option_contracts c ON c.ts_code=o.ts_code
                WHERE o.trade_date=? AND c.underlying_symbol=? AND c.metal=? AND o.iv IS NOT NULL
                  AND abs(c.exercise_price-?)*1.0/ ? <=0.03 AND o.vol>0 AND o.iv_calc_at_cst<=?
                GROUP BY o.price_basis,o.t_basis""",
                (
                    v["trade_date"],
                    v["underlying_symbol"],
                    req["product"],
                    v["forward"],
                    v["forward"],
                    min(v["known_at"], req["as_of"]),
                ),
            ).fetchall()
            if len(legs) == 1:
                basis, term, n, vol, weighted, latest = legs[0]
                v.update(leg_basis=basis, leg_count=n, leg_stamp=latest)
                v["legs_verified"] = bool(
                    basis == "close"
                    and term == "trading_days"
                    and vol
                    and vol == v["atm_volume"]
                    and math.isclose(weighted / vol, v["atm_iv"], abs_tol=1e-9)
                )
                if v["legs_verified"]:
                    v["basis"] = "option close + futures close; trading days / 252"
        if not v["legs_verified"]:
            v.pop("spread_term_vp", None)
    save("volatility", v)


def research(question, as_of, *, symbol=None, trade_date=None, intent="auto", account=None, task=None):
    req = route(question, as_of, symbol=symbol, trade_date=trade_date, intent=intent, task=task)
    data = {}
    limits = []
    sources = []
    modules = req["modules"]

    def save(key, row):
        if not row:
            limits.append("MISSING:" + key)
            return
        data[key] = row
        sources.append(dict(source=row["source"], known_at=row["known_at"], field=key))
        if row.get("trade_date") and row["trade_date"] != req["trade_date"]:
            limits.append("PRIOR_DATE:" + key + ":" + row["trade_date"])

    def result(state):
        return dict(req, status=state, data=data, limits=limits, sources=sources)

    if account is not None:
        if "portfolio" not in modules:
            raise ValueError("explicit portfolio request required for private data")
        from .portfolio import portfolio

        try:
            return portfolio(req, account)
        except (ValueError, OSError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
            # Do not include private input or raw exception messages in errors.
            reason = (
                str(exc)
                if isinstance(exc, ValueError) and re.fullmatch("[A-Z_]{3,64}", str(exc))
                else "INVALID_OR_UNAVAILABLE_SNAPSHOT"
            )
            limits.append(reason)
            return result("NEEDS_INPUT")
    if not modules or "portfolio" in modules:
        limits.append("ACCOUNT_SNAPSHOT_REQUIRED" if modules else "EXACT_SYMBOL_REQUIRED")
        if "options" in modules:
            limits.append("ETF_CHAIN_AND_HEDGE_TERMS_REQUIRED")
        return result("NEEDS_INPUT")
    if modules[0] in ("equity", "etf") and not STOCK.fullmatch(req["symbol"]):
        limits.append("UNSUPPORTED_MARKET")
        return result("LIMITED")
    if "etf" in modules:
        data["premium_pct"] = None

    def collect(dbname, fn):
        try:
            with closing(_connect(dbname)) as db:
                return fn(db, req, save)
        except (OSError, sqlite3.Error, ValueError) as ex:
            limits.append(dbname + ":" + type(ex).__name__)

    if "equity" in modules:
        collect("TUSHARE", _stock)
    if "etf" in modules:
        data["premium_pct"] = collect("TUSHARE", _fund)
        if data["premium_pct"] is None:
            limits.append("NAV_SAME_DAY_REQUIRED")
    if "commodity" in modules:
        collect("TUSHARE", future)
        collect("METALS", _commodity)
        if "options" in modules:
            collect("SHFE_OPTIONS", _options)
            f = data.get("future")
            v = data.get("volatility")
            if v and not v["legs_verified"]:
                limits.append("UNVERIFIED_IV_BASIS")
            if (
                not f
                or not v
                or f["trade_date"] != v["trade_date"]
                or f["ts_code"].split(".")[0] != v["underlying_symbol"]
            ):
                limits.append("UNALIGNED_CONTRACT_OR_DAY")
            elif (
                not f.get("close")
                or not v.get("forward")
                or not math.isclose(f["close"], v["forward"], abs_tol=1e-8)
            ):
                limits.append("FORWARD_CLOSE_MISMATCH")
            if v and any(x in limits for x in ("UNALIGNED_CONTRACT_OR_DAY", "FORWARD_CLOSE_MISMATCH")):
                v.pop("spread_term_vp", None)
    elif "options" in modules:
        limits.append("EQUITY_OPTION_ADAPTER_REQUIRED")
    return result("LIMITED" if limits or not sources else "OK")
