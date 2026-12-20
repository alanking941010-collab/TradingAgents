"""Read-only straddle research. Price marks are never promoted to executable orders."""

import datetime as dt
import math
from contextlib import closing

from .iv_verification import RATE, calendar, positive, price, solve, term
from .metal_specs import profile
from .request import CST, clock
from .store import _connect


def require(condition, why):
    if not condition:
        raise ValueError(why)


def timestamp(raw):
    t = dt.datetime.fromisoformat(raw)
    require(t.tzinfo is not None, "ZONE_REQUIRED")
    return t.astimezone(CST)


def screen(book, code, strike, day, remaining, lots, cutoff):
    """Require same-day exchange times for C/P and the actual hedge future."""
    require(
        positive(strike) and type(lots) is int and lots > 0 and type(remaining) is int and remaining > 0,
        "BAD_SIZE_TERM",
    )
    decision = timestamp(book["decision"])
    times = []
    mid = {}
    spec = profile(code)
    require(
        decision <= timestamp(cutoff)
        and decision.strftime("%Y%m%d") == day
        and dt.time(14, 59) <= decision.time() <= dt.time(15),
        "DECISION_TIME",
    )
    for side in ("F", "C", "P"):
        x = book[side]
        expected = code + ("" if side == "F" else side + f"{strike:g}") + ".SHF"
        require(x["code"] == expected and x["multiplier"] == spec.multiplier, "CONTRACT_OR_UNIT")
        require(x.get("exchange_time") and x.get("received_time"), "MISSING_QUOTE_CLOCK")
        t = timestamp(x["exchange_time"])
        r = timestamp(x["received_time"])
        times.append(t)
        require(
            t.strftime("%Y%m%d") == day
            and t.time() >= dt.time(14, 59)
            and t <= r <= decision
            and (decision - t).total_seconds() <= 2,
            "STALE_OR_FUTURE",
        )
        bid, ask = x["bid"], x["ask"]
        require(positive(bid) and positive(ask) and bid <= ask, "INVALID_BOOK")
        mid[side] = (bid + ask) / 2
        require((ask - bid) / mid[side] <= (0.002 if side == "F" else 0.10), "WIDE_MARKET")
        require(
            all(type(x.get(k)) is int and x[k] > 0 for k in ("bid_size", "ask_size", "volume")),
            "DEPTH_OR_VOLUME",
        )
        if side != "F":
            require(min(x["bid_size"], x["ask_size"], x["volume"]) >= lots, "THIN_LEG")
    require((max(times) - min(times)).total_seconds() <= 1, "ASYNCHRONOUS")
    factor = math.exp(RATE * remaining / 252)
    parity = strike + factor * (mid["C"] - mid["P"])
    lo = strike + factor * (book["C"]["bid"] - book["P"]["ask"])
    hi = strike + factor * (book["C"]["ask"] - book["P"]["bid"])
    require(lo <= book["F"]["ask"] and hi >= book["F"]["bid"] and positive(parity), "PARITY_CONFLICT")
    return mid, parity


def cost(x, quantity, mult, impact, fee):
    """Cash for crossing visible touch relative to midpoint; impact in price units."""
    require(
        all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in (impact, fee)), "INVALID_COST"
    )
    if quantity == 0:
        return 0, 0
    name = "ask" if quantity > 0 else "bid"
    require(min(x[name + "_size"], x["volume"]) >= abs(quantity), "THIN_TRADE")
    fill = x[name] + math.copysign(impact, quantity)
    require(positive(fill), "NONPOSITIVE_FILL")
    mid = (x["bid"] + x["ask"]) / 2
    return (fill - mid) * quantity * mult, abs(quantity) * fee


def risk(f, k, n, side, premium):
    cp = 1 if side == "C" else -1
    t = n / 252
    sig = solve(f, k, t, cp, premium)
    require(
        sig is not None and sig > 1e-5 and premium > math.exp(-RATE * t) * max(0, cp * (f - k)), "NO_VALID_IV"
    )
    require(abs(price(f, k, t, sig, cp) - premium) < 1.1e-7, "REPRICING")
    a = math.log(f / k) / (sig * math.sqrt(t)) + sig * math.sqrt(t) / 2
    b = a - sig * math.sqrt(t)
    df = math.exp(-RATE * t)
    pdf = math.exp(-a * a / 2) / math.sqrt(2 * math.pi)
    v = f * df * pdf * math.sqrt(t)
    return dict(
        iv=sig,
        delta=cp * df * math.erfc(-cp * a / math.sqrt(2)) / 2,
        gamma=df * pdf / (f * sig * math.sqrt(t)),
        theta=RATE * premium - df * f * pdf * sig / (2 * math.sqrt(t)),
        vega=v,
        vanna=-df * pdf * b / sig,
        volga=v * a * b / sig,
    )


def replay(
    code,
    strike,
    dates,
    remaining,
    rows,
    *,
    basis,
    cutoff,
    lots=10,
    side=1,
    option_fee=15,
    future_fee=75,
    option_impact=0,
    future_impact=0,
):
    require(
        type(side) is int and side in (-1, 1) and type(lots) is int and lots > 0 and positive(strike),
        "POSITION",
    )
    require(all(dt.date.fromisoformat(d).weekday() < 5 for d in dates), "WEEKEND")
    require(
        basis in ("quotes", "close", "settle")
        and len(rows) == len(dates) >= 2
        and sorted(set(dates)) == dates
        and type(remaining) is int
        and remaining >= 1,
        "WINDOW",
    )
    require(
        all(
            type(v) in (int, float) and math.isfinite(v) and v >= 0
            for v in (option_fee, future_fee, option_impact, future_impact)
        ),
        "INVALID_COST",
    )
    require(basis == "quotes" or not (option_impact or future_impact), "MARKS_NOT_FILLS")
    mult = profile(code).multiplier
    held = 0
    path = []
    fees = slip = option = hedge = 0.0
    entry = 0.0
    greeks = dict.fromkeys(("delta", "gamma", "theta", "vega", "vanna", "volga"), 0.0)
    prev = None
    last = len(dates) - 1
    size = lots * side
    for i, (d, x) in enumerate(zip(dates, rows, strict=True)):
        require(x["day"] == d and dt.date.fromisoformat(d) <= clock(cutoff).date(), "DAY")
        n = remaining + last - i
        if basis == "quotes":
            marks, f = screen(x, code, strike, d, n, lots, cutoff)
        else:
            require(
                x["symbol"] == code
                and x["basis"] == basis
                and x["strike"] == strike
                and timestamp(x["known_at"]) <= timestamp(cutoff),
                "MIXED_MARK",
            )
            marks = x
            f = x["F"]
        require(all(positive(marks[k]) for k in "FCP"), "INVALID_PRICE")
        g = {k: risk(f, strike, n, k, marks[k]) for k in "CP"}
        premium = marks["C"] + marks["P"]
        target = round(-size * sum(y["delta"] for y in g.values())) if i < last else 0
        if not i:
            entry = lots * mult * sum(y["vega"] for y in g.values()) / 100
        if prev:
            f0, mid0, g0, pre0 = prev
            df = f - f0
            dhedge = held * mult * (marks["F"] - mid0)
            hedge += dhedge
            option += size * mult * (premium - pre0)
            greeks["delta"] += dhedge
            for k in "CP":
                y = g0[k]
                dv = g[k]["iv"] - y["iv"]
                for key, move in dict(
                    delta=df, gamma=0.5 * df**2, theta=1 / 252, vega=dv, vanna=df * dv, volga=0.5 * dv**2
                ).items():
                    greeks[key] += size * mult * y[key] * move
        trade = target - held
        legs = size if i == 0 else -size if i == last else 0
        if basis == "quotes":
            for key, qty in [("C", legs), ("P", legs), ("F", trade)]:
                sc, fc = cost(
                    x[key],
                    qty,
                    mult,
                    future_impact if key == "F" else option_impact,
                    future_fee if key == "F" else option_fee,
                )
                slip += sc
                fees += fc
        else:
            fees += 2 * abs(legs) * option_fee + abs(trade) * future_fee
        path.append(
            dict(
                day=d,
                hedge=target,
                rebalance=trade,
                underlying=marks["F"],
                forward=f,
                premium=premium,
                iv_c=g["C"]["iv"],
                iv_p=g["P"]["iv"],
            )
        )
        prev = (f, marks["F"], g, premium)
        held = target
    require(entry > 1e-6 and held == 0, "UNSTABLE_VEGA")
    gross = option + hedge
    net = gross - fees - slip
    greeks.update(residual=gross - sum(greeks.values()), fees=-fees, slippage=-slip)
    require(math.isclose(sum(greeks.values()), net, abs_tol=0.001), "PNL_BRIDGE")
    return dict(
        symbol=code,
        strike=strike,
        side=side,
        lots=lots,
        unit=mult,
        basis=basis,
        status="QUOTE_PROXY" if basis == "quotes" else "MARK_ONLY",
        execution_allowed=False,
        entry_vega=entry,
        option=option,
        futures=hedge,
        fees=fees,
        slippage=slip,
        net=net,
        net_points=net / entry,
        stress_cny=[gross - x * (fees + slip) for x in (0, 1, 2)],
        greeks=greeks,
        points={k: v / entry for k, v in greeks.items()},
        path=path,
    )


def snapshot_audit(db, code, dates, cut):
    profile(code)
    rows = db.execute(
        """select trade_date,bid,ask,volume,updated_at_cst from v_cst_akshare_option_snapshot
      where metal=? and contract_month=? and trade_date between ? and ? and updated_at_cst<=?""",
        (code[:2], code[2:], dates[0], dates[-1], cut),
    ).fetchall()
    rows = [x for x in rows if x[0] in dates]
    return dict(
        rows=len(rows),
        sessions=len({x[0] for x in rows}),
        usable_pairs=sum(positive(b) and positive(a) and b <= a for _, b, a, _, _ in rows),
        volume_reported=sum(v is not None for *_, v, _at in rows),
        last_ingest=max((x[-1] for x in rows), default=None),
        status="BLOCKED",
        reasons=["NO_EXCHANGE_QUOTE_TIME", "NO_VISIBLE_SIZE", "NO_SYNC_HEDGE_BOOK"],
        execution_allowed=False,
        fill_pnl=None,
    )


def audit_market(code, dates, cutoff, quote_rows=None):
    spec = profile(code)
    day = dates[-1]
    require(max(dates) <= clock(cutoff).strftime("%Y%m%d"), "FUTURE_DAY")
    require(clock(cutoff) <= dt.datetime.now(CST) and code[:2] in ("CU", "AU", "AG", "AL"), "CUTOFF")
    with closing(_connect("SHFE_OPTIONS")) as db:
        cal = calendar(db, dates[0], day)
        length, at = term(cal, dates[0], day)
        require(
            length == len(dates) - 1
            and at
            and at <= cutoff
            and sorted(k for k, (flag, _) in cal.items() if flag) == dates,
            "INCOMPLETE_CALENDAR",
        )
        diag = snapshot_audit(db, code, dates, cutoff)
        fut = {
            d: (cl, st, t)
            for d, cl, st, t in db.execute(
                "select trade_date,close,settle,updated_at_cst from v_cst_futures_daily where ts_code=? and trade_date between ? and ? and updated_at_cst<=? and vol>0",
                (code + ".SHF", dates[0], day, cutoff),
            )
        }
        require(sorted(fut) == dates, "FUTURES_GAP")
        raw = db.execute(
            """select o.trade_date,c.call_put,c.exercise_price,c.maturity_date,c.per_unit,o.close,o.settle,o.updated_at_cst,c.updated_at_cst,c.maturity_repaired_at_cst,o.ts_code from v_cst_option_daily o join v_cst_option_contracts c using(ts_code) where c.metal=? and c.underlying_symbol=? and c.exchange='SHFE' and o.vol>0 and o.trade_date between ? and ? and o.updated_at_cst<=? and c.updated_at_cst<=? and (c.maturity_repaired_at_cst is null or c.maturity_repaired_at_cst<=?)""",
            (code[:2], code, dates[0], day, cutoff, cutoff, cutoff),
        ).fetchall()
        legs = {(x[0], x[1], x[2]): x for x in raw}
        require(
            len(legs) == len(raw) > 0
            and all(x[4] == spec.multiplier and x[10] == code + x[1] + f"{x[2]:g}.SHF" for x in raw),
            "LEG_OR_LOT",
        )
        (expiry,) = {x[3] for x in raw}
        n, known = term(calendar(db, day, expiry), day, expiry)
        require(n and known and known <= cutoff, "EXPIRY")
        both = {k for d, s, k in legs if d == dates[0] and s == "C" and (d, "P", k) in legs}
        require(both, "NO_PAIR")
        strike = min(both, key=lambda k: (abs(fut[dates[0]][0] - k), k))
        out = dict(
            contract=code,
            strike=strike,
            dates=dates,
            remaining=n,
            quote_gate=diag,
            as_of=cutoff,
            execution_allowed=False,
        )
        for j, base in enumerate(("close", "settle")):
            try:
                data = []
                for d in dates:
                    c, p = (legs[d, s, strike] for s in "CP")
                    data.append(
                        dict(
                            day=d,
                            symbol=code,
                            strike=strike,
                            basis=base,
                            F=fut[d][j],
                            C=c[5 + j],
                            P=p[5 + j],
                            known_at=max(fut[d][2], c[7], c[8], p[7], p[8], p[9] or "", c[9] or ""),
                        )
                    )
                out[base] = replay(code, strike, dates, n, data, basis=base, cutoff=cutoff)
            except (KeyError, ValueError) as exc:
                out[base] = dict(status="UNAVAILABLE", error=str(exc))
        if quote_rows is not None:
            # A preselected strike and timestamp are required: the closing print is not a pre-trade signal.
            chosen = quote_rows["strike"]
            require(positive(chosen) and len(quote_rows["sessions"]) == len(dates), "QUOTE_SHAPE")
            require(
                timestamp(quote_rows["selected_at"]) < timestamp(quote_rows["sessions"][0]["decision"])
                and quote_rows["contract"] == code
                and quote_rows["expiry"] == expiry
                and all((d, c, chosen) in legs for d in dates for c in "CP"),
                "SELECTION_OR_ACTUAL_MONTH",
            )
            params = {
                k: quote_rows[k]
                for k in ("option_fee", "future_fee", "option_impact", "future_impact", "lots", "side")
            }
            out["quotes"] = replay(
                code, chosen, dates, n, quote_rows["sessions"], basis="quotes", cutoff=cutoff, **params
            )
        return out


def market_curve(anchor, day, cutoff):
    """Traded OTM 25-delta risk reversal in vol points; do not extrapolate wings."""
    from .option_panel import chain, high_frequency, window

    out = []
    with closing(_connect("SHFE_OPTIONS")) as db, closing(_connect("TUSHARE")) as ts:
        dates = [
            x[0]
            for x in ts.execute(
                "select cal_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by 1 desc limit 181",
                (day,),
            )
        ]
        profile(anchor)
        product = anchor[:2]
        for step in range(4):
            year, month = divmod(int(anchor[2:4]) * 12 + int(anchor[4:]) - 1 + step, 12)
            code = f"{product}{year % 100:02d}{month + 1:02d}"
            point = dict(code=code, day=day)
            out.append(point)
            bars = [
                dict(x)
                for x in ts.execute(
                    "select trade_date,ts_code,close,settle,vol,_ingested_at_cst known_at from v_cst_raw_fut_daily where ts_code=? and trade_date<=? and _ingested_at_cst<=? order by 1 desc limit 181",
                    (code + ".SHF", day, cutoff),
                )
            ]
            try:
                n, expiry, cl, st, _ = chain(db, code, day, bars[0], cutoff)
                rv, _ = window(bars, dates, n)
                point.update(
                    n=n,
                    expiry=expiry,
                    rv=rv["value"],
                    close=cl["iv"],
                    settle=st.get("iv") if st["valid"] else None,
                )
            except (ValueError, KeyError, IndexError, ArithmeticError):
                point["error"] = "NO_MATCHED_DAILY_PAIR"
                continue
            try:
                point["hf5"] = high_frequency(db, code, dates, n, 5, cutoff)[0]["value"]
            except (ValueError, KeyError, ArithmeticError):
                point["hf5"] = None
            f = bars[0]["close"]
            wings: dict[str, dict] = {}
            for side in "CP":
                items = []
                for k, px in db.execute(
                    """select c.exercise_price,o.close from v_cst_option_daily o join v_cst_option_contracts c using(ts_code) where o.trade_date=? and c.metal=? and c.underlying_symbol=? and c.call_put=? and c.maturity_date=? and o.vol>0 and c.updated_at_cst<=? and o.updated_at_cst<=? and (c.maturity_repaired_at_cst is null or c.maturity_repaired_at_cst<=?)""",
                    (day, product, code, side, expiry, cutoff, cutoff, cutoff),
                ):
                    if not positive(px) or not positive(k) or (k - f) * (1 if side == "C" else -1) <= 0:
                        continue
                    try:
                        y = risk(f, k, n, side, px)
                    except ValueError:
                        continue
                    items.append((abs(y["delta"]), y["iv"], k))
                low = max((x for x in items if x[0] <= 0.25), default=None)
                hi = min((x for x in items if x[0] >= 0.25), default=None)
                if (
                    low
                    and hi
                    and hi[0] - low[0] <= 0.20
                    and (low[2] - hi[2]) * (1 if side == "C" else -1) >= 0
                ):
                    wings[side] = dict(
                        lo=low,
                        hi=hi,
                        iv=low[1]
                        if low == hi
                        else low[1] + (0.25 - low[0]) * (hi[1] - low[1]) / (hi[0] - low[0]),
                    )
            point["wings"] = wings
            point["rr25_call_minus_put_vp"] = (
                100 * (wings["C"]["iv"] - wings["P"]["iv"]) if len(wings) == 2 else None
            )
    return out
