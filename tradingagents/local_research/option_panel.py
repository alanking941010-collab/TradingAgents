"""Bounded, as-of commodity review additions. Rows never enter prompts directly."""

import math
import re
import sqlite3
from contextlib import closing
from statistics import mean, stdev

from .iv_history import value
from .iv_verification import calendar, positive, term
from .metal_specs import PROFILES, profile
from .panel_ledger import ledger, require
from .store import _connect, _stamp


def warrants(db, days, cut):
    rows = db.execute(
        """select trade_date,warehouse,vol,vol_chg,_ingested_at from v_fut_wsr_dedup
    where exchange='SHFE' and symbol='CU' and fut_name='铜' and unit='吨' and trade_date in (?,?) limit 1001""",
        days,
    ).fetchall()
    require(0 < len(rows) < 1001)
    groups = {d: {} for d in days}
    times = []
    # A warehouse name can contain 保税 for ordinary CU too. The exact product filters above exclude BC.
    for day, name, amount, change, stamp in rows:
        at = _stamp(stamp)
        require(at and at <= cut and name and not re.search("合计|总计|小计", name))
        require(name not in groups[day] and amount is not None and amount >= 0 and math.isfinite(amount))
        groups[day][name] = (amount, change)
        times.append(at)
    today, prev = [groups[d] for d in days]
    require(today and today.keys() == prev.keys())
    for key, (amount, change) in today.items():
        require(change is not None and amount - prev[key][0] == change)
    return dict(
        volume=sum(v[0] for v in today.values()),
        change=sum(v[1] for v in today.values()),
        warehouses=len(today),
    ), max(times)


def seats(db, sym, day, cut, oi):
    rows = db.execute(
        """select broker,long_hld,short_hld,_ingested_at_cst from v_cst_raw_fut_holding
    where exchange='SHFE' and symbol=? and trade_date=? limit 161""",
        (sym, day),
    ).fetchall()
    require(0 < len(rows) <= 160 and positive(oi))
    names = set()
    times = []
    longs = []
    shorts = []
    for name, lots, short, stamp in rows:
        at = _stamp(stamp)
        require(at and at <= cut and name and name not in names and not re.search("总计|合计|小计", name))
        names.add(name)
        times.append(at)
        for q, side in ((lots, longs), (short, shorts)):
            if positive(q):
                side.append(q)
    require(len(longs) == len(shorts) == 20 and max(sum(longs), sum(shorts)) <= oi)
    return dict(
        long_lots=sum(longs), short_lots=sum(shorts), net_lots=sum(longs) - sum(shorts), oi_lots=oi
    ), max(times)


def window(bars, dates, n):
    require(2 <= n <= 504 and len(bars) >= n + 1 and len(dates) >= n + 1)
    span = bars[: n + 1]
    require([b["trade_date"] for b in span] == dates[: n + 1])
    require(
        all(b["ts_code"] == span[0]["ts_code"] and positive(b["close"]) and positive(b["vol"]) for b in span)
    )
    ret = [math.log(x["close"] / y["close"]) for x, y in zip(span, span[1:])]
    return dict(
        start=int(dates[n]),
        end=int(dates[0]),
        observations=n,
        frequency_days=1,
        annualization=252,
        value=stdev(ret) * math.sqrt(252),
        rms=math.sqrt(252 * mean(x * x for x in ret)),
    ), max(x["known_at"] for x in span)


def high_frequency(db, sym, dates, n, minutes, cut):
    require(len(dates) > n > 0)
    rows = db.execute(
        """select trade_date,sum_sq_returns,rv,rv_cont,bar_count,session_status,annualization,calc_at_cst
        from v_cst_contract_realized_vol where contract=? and freq=? and trade_date>? and trade_date<=? order by trade_date desc limit ?""",
        (sym, f"rv_{minutes}min", dates[n], dates[0], n + 1),
    ).fetchall()
    require([x[0] for x in rows] == dates[:n])
    times = []
    for _, sq, total, cont, bars, status, annual, stamp in rows:
        at = _stamp(stamp)
        require(at and at <= cut and bars > 0 and status == "complete" and annual == 252)
        require(0 <= cont <= total + 1e-9 and math.isclose(total**2, sq * 252, rel_tol=1e-6, abs_tol=1e-10))
        times.append(at)
    return dict(
        start=int(dates[n]),
        end=int(dates[0]),
        observations=n,
        minutes=minutes,
        annualization=252,
        value=math.sqrt(252 * mean(x[1] for x in rows)),
        continuous=math.sqrt(mean(x[3] ** 2 for x in rows)),
    ), max(times)


def chain(db, sym, day, anchor, cut):
    spec = profile(sym)
    rows = [
        dict(r)
        for r in db.execute(
            """select o.trade_date day,o.ts_code code,c.underlying_symbol symbol,c.call_put side,c.exercise_price k,
    c.maturity_date expiry,c.per_unit mult,o.vol,o.close,o.settle,o.updated_at_cst q_at,c.updated_at_cst c_at,c.maturity_repaired_at_cst repair
    from v_cst_option_daily o join v_cst_option_contracts c using(ts_code) where o.trade_date=? and c.exchange='SHFE' and c.metal=? and c.underlying_symbol=? and o.vol>0 limit 2001""",
            (day, sym[:2], sym),
        )
    ]
    require(0 < len(rows) < 2001)
    expiry = rows[0]["expiry"]
    times = [anchor["known_at"]]
    quotes = []
    for row in rows:
        require(row["expiry"] == expiry and row["mult"] == spec.multiplier)
        for key in ("q_at", "c_at", "repair"):
            if key == "repair" and row[key] is None:
                continue
            at = _stamp(row[key])
            require(at and at <= cut)
            times.append(at)
        quotes.append(dict(row, strike=row["k"]))
    n, cal_at = term(calendar(db, day, expiry), day, expiry)
    require(n and cal_at and cal_at <= cut)
    times.append(cal_at)
    other = db.execute(
        "select close,settle,updated_at_cst from v_cst_futures_daily where ts_code=? and trade_date=?",
        (sym + ".SHF", day),
    ).fetchall()
    require(len(other) == 1)
    at = _stamp(other[0][2])
    require(at and at <= cut)
    times.append(at)
    inputs = dict(
        future=dict(other[0]),
        reference=anchor,
        sessions=n,
        symbol=sym,
        day=day,
        blocked=[],
        expiry=expiry,
        quotes=quotes,
    )
    close = value(inputs, "close")
    settle = value(inputs, "settle")
    require(close["valid"])
    return n, expiry, close, settle, max(times)


def marks(db, sym, first, last):
    return [
        dict(r)
        for r in db.execute(
            """select o.trade_date day,o.ts_code code,c.underlying_symbol symbol,c.call_put side,c.exercise_price k,
    c.maturity_date expiry,c.per_unit mult,o.vol,o.close,o.settle,o.updated_at_cst q_at,c.updated_at_cst c_at,c.maturity_repaired_at_cst repair
    from v_cst_option_daily o join v_cst_option_contracts c using(ts_code) where o.trade_date between ? and ? and c.exchange='SHFE' and c.metal=? and c.underlying_symbol=? limit 12001""",
            (first, last, sym[:2], sym),
        )
    ]


MISSING = (sqlite3.Error, ValueError, KeyError, TypeError, ArithmeticError, IndexError, FileNotFoundError)


def enrich(r, data, limits, add):
    day = r["trade_date"]
    cut = r["as_of"]
    anchor = data.get("future") or {}
    code = anchor.get("ts_code")
    vol = data.get("volatility") or {}
    if not code or anchor.get("trade_date") != day or not vol.get("legs_verified") or "rv_term" not in vol:
        if r.get("product") == "AL":
            limits.append("ALUMINUM_PANEL_ANCHOR_UNAVAILABLE")
        if r.get("product") == "AG":
            limits.append("SILVER_PANEL_ANCHOR_UNAVAILABLE")
        if r.get("product") == "AU":
            limits.append("GOLD_PANEL_ANCHOR_UNAVAILABLE")
        return

    def emit(field, scope, values, source, at):
        require(
            at and at <= cut and all(type(t) in (int, float) and math.isfinite(t) for t in values.values())
        )
        add(field, scope, values, [dict(source=source, known_at=at)], period=day)

    n = int(vol["term_trading_days"])
    for size, rv in data.get("realized_volatility", {}).get("windows", {}).items():
        if rv and rv["contract"] == code and rv["trade_date"] == day and int(size) != n:
            emit(
                "contract_rv",
                code,
                dict(
                    value=rv["value"],
                    observations=rv["observations"],
                    start=int(rv["first"]),
                    end=int(day),
                    annualization=252,
                    frequency_days=1,
                ),
                rv["source"],
                rv["known_at"],
            )
    product = r.get("product")
    if product not in PROFILES or r.get("iv_mode") != "review" or r.get("contract") != code:
        return
    if not re.fullmatch(product + r"\d{2}(?:0[1-9]|1[0-2])\.SHF", code):
        raise ValueError("wrong panel product")
    curve = data.get("futures_curve", {})
    months = [
        b
        for b in curve.get("contracts", [])
        if b["trade_date"] == day
        and b["delivery_month"]
        >= next((y["delivery_month"] for y in curve["contracts"] if y["ts_code"] == code), "9999-99")
    ][:4]
    if not curve.get("complete") or not months or months[0]["ts_code"] != code:
        limits.append("PANEL_NO_EXACT_CURVE")
        return
    try:
        with closing(_connect("TUSHARE")) as tu, closing(_connect("SHFE_OPTIONS")) as op:
            dates = tu.execute(
                "select cal_date,pretrade_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by cal_date desc limit 505",
                (day,),
            ).fetchall()
            require(
                len(dates) >= 6 and dates[0][0] == day and all(x[1] == y[0] for x, y in zip(dates, dates[1:]))
            )
            dates = [t[0] for t in dates]
            if product == "CU" and ("warrants" not in data or "NO_VERIFIED_SAME_DAY_WARRANTS" in limits):
                try:
                    vals, at = warrants(tu, dates[:2], cut)
                    emit("warrants", code, vals, "v_fut_wsr_dedup", at)
                    if "NO_VERIFIED_SAME_DAY_WARRANTS" in limits:
                        limits.remove("NO_VERIFIED_SAME_DAY_WARRANTS")
                except MISSING:
                    pass
            for i, b in enumerate(months):
                target = b["ts_code"]
                sym = target.split(".")[0]
                require(re.fullmatch(product + r"\d{2}(?:0[1-9]|1[0-2])\.SHF", target))
                emit(
                    "curve",
                    target,
                    dict(
                        close=b["close"],
                        oi=b["oi"],
                        vol=b["vol"],
                        anchor_minus_close=anchor["close"] - b["close"],
                    ),
                    b["source"],
                    max(b["known_at"], anchor["known_at"]),
                )
                if i < 2 and (i or not data.get("seat_positioning")):
                    try:
                        vals, at = seats(tu, sym, day, cut, b["oi"])
                        emit(
                            "seat_positioning", target, vals, "v_cst_raw_fut_holding", max(b["known_at"], at)
                        )
                        if not i and "DATED_SEAT_PROXY_UNAVAILABLE" in limits:
                            limits.remove("DATED_SEAT_PROXY_UNAVAILABLE")
                    except MISSING:
                        pass
                try:
                    bars = [
                        dict(x)
                        for x in tu.execute(
                            "select trade_date,ts_code,close,settle,vol,oi,_ingested_at_cst known_at from v_cst_raw_fut_daily where ts_code=? and trade_date<=? and _ingested_at_cst<=? order by trade_date desc limit 505",
                            (target, day, cut),
                        )
                    ]
                    require(
                        bars
                        and bars[0]["trade_date"] == day
                        and bars[0]["close"] == b["close"]
                        and bars[0]["oi"] == b["oi"]
                    )
                    for bar in bars:
                        bar["known_at"] = _stamp(bar["known_at"])
                        require(bar["known_at"] and bar["known_at"] <= cut)
                    count, expiry, close, settle, at = chain(op, sym, day, bars[0], cut)
                    rv, known = window(bars, dates, count)
                    if not i:
                        require(
                            n == count
                            and math.isclose(close["iv"], vol["atm_iv"], abs_tol=1e-7)
                            and math.isclose(rv["value"], vol["rv_term"], abs_tol=1e-9)
                        )
                    else:
                        emit("contract_rv", target, rv, "v_cst_raw_fut_daily", known)
                    vals = dict(
                        atm_iv=close["iv"],
                        term_trading_days=count,
                        rv_term=rv["value"],
                        spread_term_vp=100 * (close["iv"] - rv["value"]),
                        expiry=int(expiry),
                    )
                    if product in ("AU", "AG", "AL"):
                        vals.update(
                            close_legs=len(close["legs"]),
                            close_volume=close["volume"],
                            forward_close=bars[0]["close"],
                        )
                        if settle["valid"]:
                            vals.update(
                                settle_legs=len(settle["legs"]),
                                settle_volume=settle["volume"],
                                forward_settle=bars[0]["settle"],
                            )
                        else:
                            limits.extend(
                                "SETTLE_IV_UNAVAILABLE:" + sym + ":" + err for err in settle["errors"]
                            )
                    if settle["valid"]:
                        vals.update(
                            settle_iv=settle["iv"], settle_spread_vp=100 * (settle["iv"] - rv["value"])
                        )
                    emit("month_iv", target, vals, "SHFE.chain+calendar+Tushare", max(at, known))
                except MISSING:
                    limits.append("MONTH_EVIDENCE_INCOMPLETE:" + sym)
                    continue
                if i >= 2:
                    continue
                for freq in (5, 15):
                    for size in sorted({count, 5, 20}):
                        try:
                            vals, stamp = high_frequency(op, sym, dates, size, freq, cut)
                            emit("hf_rv", target, vals, "v_cst_contract_realized_vol", stamp)
                        except MISSING:
                            if size == count:
                                limits.append("HF_WINDOW_INCOMPLETE:" + sym + ":" + str(freq))
                if i and count != 20:
                    try:
                        vals, stamp = window(bars, dates, 20)
                        emit("contract_rv", target, vals, "v_cst_raw_fut_daily", stamp)
                    except MISSING:
                        pass
                try:
                    path = marks(op, sym, dates[5], day)
                except MISSING:
                    limits.append("HEDGE_QUOTES_UNAVAILABLE:" + sym)
                    continue
                for basis in ("close", "settle"):
                    try:
                        require(len(path) <= 12000 and [x["trade_date"] for x in bars[:6]] == dates[:6])
                        vals, stamp = ledger(bars[:6][::-1], path, expiry, count, cut, sym, basis)
                        emit(
                            "straddle_" + basis, target, vals, "SHFE.CP+Tushare.hedge_replay", max(at, stamp)
                        )
                    except MISSING:
                        limits.append("HEDGE_REPLAY_UNAVAILABLE:" + sym + ":" + basis)
            limits.extend(["NO_SYNCHRONOUS_EXECUTION_QUOTES", "MARKS_NOT_FILLS"])
    except MISSING:
        limits.append("OPTION_PANEL_INPUTS_INCOMPLETE")
