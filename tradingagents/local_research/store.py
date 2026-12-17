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
        # Requests have second precision. A fractional timestamp is not visible at the start of its second.
        if t.microsecond:
            t = t.replace(microsecond=0) + dt.timedelta(seconds=1)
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
    from .securities import statement

    return statement(db, req, k, annual)


def statements(code, as_of, only=None, annual=False, *, trade_date=None):
    if not as_of:
        return "AS_OF_REQUIRED"
    try:
        req = route("", as_of, symbol=code, trade_date=trade_date)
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


def future(db, req, save, limits):
    from .commodity import exact, positive

    fields = "close,settle,oi,vol"
    if req["contract"]:
        series = _ts(db, req, "fut_daily", fields, req["contract"], 24)
        day = series[0]["trade_date"] if series else None
        rows = [x for x in series if x["trade_date"] == day]
        selection = exact(rows, tuple(fields.split(",")))
        if rows and selection is None:
            limits.append("AMBIGUOUS_FUTURES_ANCHOR")
        save("future", selection if selection and positive(selection["close"]) else None)
        return
    # Align each mapping with the same-day listed contract. A conflicting mapping
    # or quote is not a reason to quietly pick a different month.
    maps = _ts(db, req, "fut_mapping", "mapping_ts_code", req["product"] + ".SHF", 48)
    for day in sorted({m["trade_date"] for m in maps}, reverse=True):
        group = [m for m in maps if m["trade_date"] == day]
        m = exact(group, ("mapping_ts_code",))
        if not m:
            limits.append("AMBIGUOUS_MAIN_MAPPING")
            break
        code = m["mapping_ts_code"]
        if not code or not re.fullmatch(req["product"] + r"\d{2}(?:0[1-9]|1[0-2])\.SHF", code):
            limits.append("INVALID_MAIN_MAPPING")
            continue
        quotes = _select(
            db,
            "raw_fut_daily",
            "ts_code,trade_date," + fields,
            "ts_code=? AND trade_date=?",
            (code, day),
            "known_at DESC",
            req,
            limit=24,
        )
        bar = exact(quotes, tuple(fields.split(",")))
        if quotes and not bar:
            limits.append("AMBIGUOUS_FUTURES_ANCHOR")
            break
        if bar and positive(bar["close"]):
            save("mapping", m)
            save("future", bar)
            return
    save("future", None)


def _options(db, req, save):
    terms = [req["product"], req["trade_date"]]
    cond = "metal=? AND trade_date=?"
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
        # Legacy RV uses a rolling series; it is never the same-delivery spread numerator.
        v["continuous_rv_diagnostic"] = {
            "rv_term": v.pop("rv_term"),
            "rv_cc_20d": v.pop("rv_cc_20d"),
            "roll_risk": True,
        }
        v["legs_verified"] = False
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='v_cst_option_daily'").fetchone():
            dated = db.execute("SELECT 1 FROM sqlite_master WHERE name='v_cst_option_contracts'").fetchone()
            extra = (
                " AND o.updated_at_cst<=? AND c.updated_at_cst<=? AND (c.maturity_repaired_at_cst is null OR c.maturity_repaired_at_cst<=?)"
                if dated
                else ""
            )
            contracts = "v_cst_option_contracts" if dated else "option_contracts"
            legs = db.execute(
                f"""SELECT o.price_basis,o.t_basis,count(*),sum(o.vol),sum(o.iv*o.vol),max(o.iv_calc_at_cst)
                FROM v_cst_option_daily o JOIN {contracts} c ON c.ts_code=o.ts_code
                WHERE o.trade_date=? AND c.underlying_symbol=? AND c.metal=? AND o.iv IS NOT NULL
                  AND abs(c.exercise_price-?)*1.0/ ? <=0.03 AND o.vol>0 AND o.iv_calc_at_cst<=? {extra}
                GROUP BY o.price_basis,o.t_basis""",
                (
                    v["trade_date"],
                    v["underlying_symbol"],
                    req["product"],
                    v["forward"],
                    v["forward"],
                    min(v["known_at"], req["as_of"]),
                    *((v["known_at"],) * 3 if dated else ()),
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
    if v and db.execute("select 1 from sqlite_master where name='v_cst_contract_realized_vol'").fetchone():
        hf = _select(
            db,
            "v_cst_contract_realized_vol",
            "contract,trade_date,rv,rv_cont,annualization,bar_count",
            "contract=? and trade_date=? and freq='rv_5min' and session_status='complete' and annualization=252",
            (v["underlying_symbol"], req["trade_date"]),
            "known_at desc",
            req,
            stamp="calc_at_cst",
            limit=2,
        )
        if len(hf) == 1 and hf[0]["rv"] is not None and hf[0]["rv"] >= 0:
            hf[0]["basis"] = (
                "one session, 5min total including jumps; rv_cont excludes breaks; not tenor matched"
            )
            save("intraday_contract_rv", hf[0])
    save("volatility", v)


def research(
    question,
    as_of,
    *,
    symbol=None,
    trade_date=None,
    intent="auto",
    account=None,
    task=None,
    compare_etf=None,
    iopv=None,
    full_text=False,
):
    req = route(question, as_of, symbol=symbol, trade_date=trade_date, intent=intent, task=task)
    data = {}
    limits = []
    sources = []
    modules = req["modules"]
    if compare_etf is not None or iopv is not None or full_text:
        from .identity import digest, encoded, identify

        if full_text and "equity" not in modules:
            raise ValueError("equity required")
        if (compare_etf is not None or iopv is not None) and "etf" not in modules:
            raise ValueError("ETF required")
        if compare_etf is not None:
            second = route("", as_of, symbol=compare_etf, trade_date=trade_date, intent="etf")
            if second["symbol"] == req["symbol"] or not STOCK.fullmatch(second["symbol"]):
                raise ValueError("distinct listed ETF required")
            compare_etf = second["symbol"]
        req["evidence_options"] = digest(encoded([compare_etf, iopv, full_text]))
        req["task_id"] = identify(req)

    def save(key, row):
        if not row:
            limits.append("MISSING:" + key)
            return
        data[key] = row
        sources.append(dict(source=row["source"], known_at=row["known_at"], field=key))
        if row.get("trade_date"):
            sources[-1]["business_day"] = row["trade_date"]
        if row.get("trade_date") and row["trade_date"] != req["trade_date"]:
            limits.append("PRIOR_DATE:" + key + ":" + row["trade_date"])

    def result(state):
        from .identity import digest, encoded

        return dict(
            req,
            status=state,
            data=data,
            limits=limits,
            sources=sources,
            vintage={
                "mode": "retrospective"
                if req["as_of"][:10].replace("-", "") > req["trade_date"]
                else "as_known",
                "source_versions_sha256": digest(encoded([sources, data])),
                "first_publication_proven": False,
            },
        )

    if account is not None:
        if "portfolio" not in modules:
            raise ValueError("explicit portfolio request required for private data")
        from .portfolio import portfolio

        try:
            from .joint import stress

            return stress(portfolio(req, account))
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
    if req.get("relation"):
        from .joint import joint

        if any((compare_etf, iopv, full_text)):
            raise ValueError("joint study takes explicit targets only")
        try:
            joint(req, data, limits, sources)
        except (OSError, sqlite3.Error, ValueError):
            limits.append("JOINT_SOURCE_UNAVAILABLE")
        return result("LIMITED" if limits or not sources else "OK")
    if "etf" in modules:
        data["premium_pct"] = None

    def collect(dbname, fn):
        try:
            with closing(_connect(dbname)) as db:
                return fn(db, req, save)
        except (OSError, sqlite3.Error, ValueError) as ex:
            limits.append(dbname + ":" + type(ex).__name__)

    if "equity" in modules:
        from .securities import stock

        collect("TUSHARE", lambda db, r, add: stock(db, r, add, data, limits, full_text=full_text))
    if "etf" in modules:
        from .etf_evidence import analyze
        from .securities import fund

        def bundle(db, r, add):
            data["premium_pct"] = fund(db, r, add, data, limits)
            analyze(db, r, add, data, limits, compare_etf, iopv)

        collect("TUSHARE", bundle)
        if data["premium_pct"] is None:
            limits.append("NAV_SAME_DAY_REQUIRED")
    if "commodity" in modules:
        collect("TUSHARE", lambda db, r, add: future(db, r, add, limits))
        from .commodity import commodity_view, futures_details, metals_details, precious_spot

        collect("TUSHARE", lambda db, r, add: futures_details(db, r, add, data, limits))
        if req["product"] in ("AU", "AG"):
            collect("TUSHARE", precious_spot)
        collect("METALS", lambda db, r, add: metals_details(db, r, add, data, limits))
        commodity_view(req, save, data, limits)
        from .metal_risk import assess, history

        bars = collect("TUSHARE", lambda db, r, add: history(db, r, data.get("future"))) or []

        def assess_available(db, r, add):
            assess(r, add, data, limits, db, bars)
            return True

        if not collect("METALS", assess_available):
            assess(req, save, data, limits, None, bars)
        if "options" in modules:
            f = data.get("future")
            collect(
                "SHFE_OPTIONS",
                lambda db, r, add: _options(db, dict(r, contract=f["ts_code"]) if f else r, add),
            )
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
            elif v and v["legs_verified"] and f["trade_date"] == req["trade_date"]:
                from .commodity import matched_rv

                rv = collect("TUSHARE", lambda db, r, add: matched_rv(db, r, f, int(v["term_trading_days"])))
                if rv:
                    save("contract_rv", rv)
                    v["rv_term"] = rv["value"]
                    v["spread_term_vp"] = 100 * (v["atm_iv"] - rv["value"])
                    v["rv_source"] = rv["contract"]
                    v["comparison_basis"] = "same delivery and number of past sessions, not a forecast"
                    v["spread_known_at"] = max(rv["known_at"], v["known_at"], f["known_at"])
                else:
                    limits.append("MATCHED_TENOR_RV_UNAVAILABLE")
        if (
            re.search("波动率|历史波动|实现波动|RV", req["question"], re.I)
            and "realized_volatility" not in data
        ):
            limits.append("REALIZED_WINDOW_UNAVAILABLE")
    elif "options" in modules:
        limits.append("EQUITY_OPTION_ADAPTER_REQUIRED")
    if "commodity" in modules and data:
        from .joint import contrast

        contrast(req, data, limits)
    from .joint import holders, one_window

    if req.get("subject"):
        collect("TUSHARE", lambda db, r, add: holders(db, r, add, limits))
    if "sessions" in req or "start_date" in req:
        collect("TUSHARE", lambda db, r, add: one_window(db, r, add, data, limits))
    return result("LIMITED" if limits or not sources else "OK")
