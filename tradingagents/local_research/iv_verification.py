"""Close/close ATM verification. Keep information cutoffs independent of calculation time."""

import math
import re
from datetime import date, timedelta

from .store import _stamp

RATE = 0.015
UNIVERSE = ("AD", "AG", "AL", "AO", "AU", "CU", "HC", "NI", "PB", "RB", "SN", "SS", "ZN")


def positive(x):
    return type(x) in (int, float) and math.isfinite(x) and x > 0


def select_mode(req, mode):
    if mode not in ("auto", "review", "strict"):
        raise ValueError("invalid iv_mode")
    cut = req["as_of"]
    d = req["trade_date"]
    later = cut[:10].replace("-", "") > d
    mode = ("review" if later else "strict") if mode == "auto" else mode
    if mode == "strict" and later:
        cut = d[:4] + "-" + d[4:6] + "-" + d[6:] + "T23:59:59+08:00"
    return mode, cut


def price(f, k, t, vol, cp):
    width = vol * math.sqrt(t)
    d = math.log(f / k) / width + width / 2
    return (
        math.exp(-RATE * t)
        * cp
        * (f * math.erfc(-cp * d / math.sqrt(2)) - k * math.erfc(-cp * (d - width) / math.sqrt(2)))
        / 2
    )


def solve(f, k, t, cp, px):
    lo, hi = 1e-6, 5.0
    if not positive(px) or px < price(f, k, t, lo, cp) - 1e-9 or px > price(f, k, t, hi, cp) + 1e-9:
        return None
    for _ in range(90):
        mid = (lo + hi) / 2
        p = price(f, k, t, mid, cp)
        if abs(p - px) < 1e-7:
            return mid
        if p < px:
            lo = mid
        else:
            hi = mid
    return None


def calendar(db, first, last):
    days = {}
    for d, o, t in db.execute(
        "select cal_date,is_open,updated_at_cst from v_cst_trade_calendar where exchange='SHFE' and cal_date between ? and ?",
        (first, last),
    ):
        days[d] = (o, _stamp(t)) if d not in days else (None, None)
    return days


def term(cal, d, end):
    start = date.fromisoformat(d)
    finish = date.fromisoformat(end)
    count = 0
    latest = ""
    if not 0 < (finish - start).days <= 730:
        return None, None
    for i in range((finish - start).days + 1):
        flag, stamp = cal.get((start + timedelta(days=i)).strftime("%Y%m%d"), (None, None))
        if not stamp or flag not in (0, 1) or (i == 0 or i == (finish - start).days) and not flag:
            return None, None
        if i:
            count += flag
        latest = max(latest, stamp)
    return count, latest


def old_check(s, legs):
    # Historical counterfactual: the previous implementation never consulted the calendar.
    if (
        not s
        or s.get("term_validity") != "ok"
        or s.get("annualization") != 252
        or not all(positive(s.get(k)) for k in ("atm_iv", "forward", "term_trading_days"))
    ):
        return False
    cut = _stamp(s.get("calc_at_cst"))
    xs = []
    if not cut:
        return False
    for x in legs:
        times = [_stamp(x.get(k)) for k in ("q_at", "c_at", "iv_at")]
        if x.get("repair") is not None:
            times.append(_stamp(x["repair"]))
        if (
            all(t and t <= cut for t in times)
            and x["iv"] is not None
            and positive(x["vol"])
            and positive(x["strike"])
            and abs(x["strike"] - s["forward"]) / s["forward"] <= 0.03
        ):
            xs.append(x)
    n = sum(x["vol"] for x in xs)
    return bool(
        n
        and n == s["atm_volume"]
        and all(x["price_basis"] == "close" and x["t_basis"] == "trading_days" for x in xs)
        and math.isclose(sum(x["vol"] * x["iv"] for x in xs) / n, s["atm_iv"], abs_tol=1e-9)
    )


FIELDS = "o.trade_date,o.ts_code,o.close,o.iv,o.vol,o.price_basis,o.t_basis,o.iv_calc_at_cst iv_at,o.updated_at_cst q_at,c.updated_at_cst c_at,c.maturity_repaired_at_cst repair,c.maturity_date expiry,c.exercise_price strike,c.call_put cp,c.underlying_symbol,c.metal,c.exchange"


def quotes(db, day, symbol):
    return [
        dict(x)
        for x in db.execute(
            f"""select {FIELDS} from v_cst_option_daily o join v_cst_option_contracts c on o.ts_code=c.ts_code where o.trade_date=? and (c.underlying_symbol=? or o.ts_code glob ?) and o.vol>0""",
            (day, symbol, symbol + "[CP]*"),
        )
    ]


def assess(s, legs, future, cal, cut, mode):
    """Pure gate used by research and full-universe scan. Input legs are from one contract-day."""
    issues = []
    d = s["trade_date"]
    sym = s["underlying_symbol"]
    m = s["metal"]
    f = s["forward"]
    origin = _stamp(s.get("calc_at_cst"))
    latest = origin
    rows = []
    result = dict(
        mode=mode,
        cutoff=cut,
        summary_at=origin,
        verified=False,
        reason_codes=issues,
        rate=RATE,
        method="Black76_close_close_252",
    )

    def fail(reason):
        if reason not in issues:
            issues.append(reason)

    def time(raw, kind, strict_origin=False):
        nonlocal latest
        t = _stamp(raw)
        if not t:
            fail("IV_MISSING_VERSION:" + kind)
            return
        if t > cut or (strict_origin and mode == "strict" and t > origin):
            fail("IV_VERSION_UNAVAILABLE:" + kind)
            return
        latest = max(latest, t)

    if mode not in ("strict", "review"):
        raise ValueError("invalid IV mode")
    if mode == "strict":
        cut = min(cut, d[:4] + "-" + d[4:6] + "-" + d[6:] + "T23:59:59+08:00")
        result["cutoff"] = cut
    if not origin or origin > cut:
        fail("IV_VERSION_UNAVAILABLE:summary")
        return result
    if s["term_validity"] != "ok":
        fail("IV_EXCLUDED:" + str(s["term_validity"]))
        return result
    if not re.fullmatch(re.escape(m) + r"\d\d(?:0[1-9]|1[0-2])", sym):
        fail("IV_CONTRACT_MISMATCH")
        return result
    if not positive(f) or not positive(s["atm_iv"]):
        fail("IV_INVALID_SUMMARY")
        return result
    if not future:
        fail("IV_FUTURE_MISSING")
        return result
    time(future["updated_at_cst"], "future")
    if future["trade_date"] != d or future["ts_code"] != sym + ".SHF":
        fail("IV_CONTRACT_MISMATCH")
    if not positive(future["close"]) or not math.isclose(f, future["close"], abs_tol=1e-8, rel_tol=0):
        fail("IV_FUTURE_CLOSE_MISMATCH")
    try:
        expiry = s["maturity_date"].replace("-", "")
        n, cal_time = term(cal, d, expiry)
    except (KeyError, TypeError, ValueError, AttributeError):
        fail("IV_EXPIRY_MISMATCH")
        return result
    if n is None:
        fail("IV_CALENDAR_INCOMPLETE")
        return result
    time(cal_time, "calendar")
    if s["annualization"] != 252 or n != s["term_trading_days"]:
        fail("IV_TERM_MISMATCH")
    if issues:
        return result
    seen = set()
    t = n / 252
    for x in legs:
        if not positive(x["vol"]):
            continue
        k = x["strike"]
        code = x["ts_code"]
        side = x["cp"]
        if not positive(k):
            fail("IV_INVALID_STRIKE")
            continue
        if abs(k - f) / f > 0.03:
            continue
        # Do not silently drop a traded in-band leg with missing IV.
        for key in ("q_at", "c_at", "iv_at"):
            time(x.get(key), key, True)
        if x.get("repair") is not None:
            time(x["repair"], "repair", True)
        if any(e.startswith(("IV_VERSION_UNAVAILABLE", "IV_MISSING_VERSION")) for e in issues):
            continue
        match = re.fullmatch(re.escape(sym) + r"([CP])(\d+(?:\.\d+)?)\.SHF", code)
        if (
            not match
            or match[1] != side
            or float(match[2]) != k
            or x["exchange"] != "SHFE"
            or x["trade_date"] != d
            or x["underlying_symbol"] != sym
            or x["metal"] != m
        ):
            fail("IV_CONTRACT_MISMATCH")
            continue
        if code in seen:
            fail("IV_DUPLICATE_LEG")
            continue
        seen.add(code)
        if (x.get("expiry") or "").replace("-", "") != expiry:
            fail("IV_EXPIRY_MISMATCH")
        if x["price_basis"] != "close":
            fail("IV_PRICE_BASIS_MISMATCH")
        if x["t_basis"] != "trading_days":
            fail("IV_TIME_BASIS_MISMATCH")
        if not positive(x["iv"]):
            fail("IV_LEG_MISSING")
            continue
        cp = 1 if side == "C" else -1
        iv = solve(f, k, t, cp, x["close"])
        if iv is None:
            fail("IV_NON_INVERTIBLE")
            continue
        if abs(price(f, k, t, x["iv"], cp) - x["close"]) > 1.1e-7 or abs(iv - x["iv"]) > 1e-7:
            fail("IV_LEG_REPRICE_MISMATCH")
        rows.append((iv, x["vol"], x["iv"]))
    if any(e.startswith(("IV_VERSION_UNAVAILABLE", "IV_MISSING_VERSION")) for e in issues):
        return result
    volume = math.fsum(x[1] for x in rows)
    result.update(leg_count=len(rows), volume=volume, known_at=latest)
    if len(rows) < 2 or len(rows) != s.get("atm_legs"):
        fail("IV_LEG_COUNT_MISMATCH")
    if not volume or volume != s["atm_volume"]:
        fail("IV_VOLUME_MISMATCH")
    if volume:
        stored = math.fsum(q * v for _, q, v in rows) / volume
        computed = math.fsum(v * q for v, q, _ in rows) / volume
        if abs(stored - s["atm_iv"]) > 1e-9 or abs(computed - s["atm_iv"]) > 1e-7:
            fail("IV_WEIGHTED_MISMATCH")
        if not issues:
            result.update(verified=True, recomputed_iv=computed, refreshed=latest > origin)
    return result


def verify(db, v, cut, mode):
    s = dict(v, calc_at_cst=v["known_at"])
    day = s["trade_date"]
    sym = s["underlying_symbol"]
    fut = db.execute(
        "select ts_code,trade_date,close,updated_at_cst from v_cst_futures_daily where ts_code=? and trade_date=?",
        (sym + ".SHF", day),
    ).fetchall()
    return assess(
        s,
        quotes(db, day, sym),
        dict(fut[0]) if len(fut) == 1 else None,
        calendar(db, day, s["maturity_date"].replace("-", "")),
        cut,
        mode,
    )
