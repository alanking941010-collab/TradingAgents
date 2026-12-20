"""Dated physical coverage and descriptive risk sensitivities for listed SHFE contracts."""

import datetime as dt
import sqlite3
from math import fsum, sqrt
from statistics import fmean

from .commodity import exact, local_date, numeric, positive, rows, wrap
from .store import _stamp, _ts

TEMPLATES = {
    "AD": ("再生铝供给", "汽车铸件需求"),
    "SS": ("不锈钢产量", "终端订单"),
    "RB": ("钢厂螺纹产量", "建筑需求"),
    "HC": ("热卷产量", "制造业需求"),
    "CU": ("精炼铜产出及矿端", "电网、家电与制造业"),
    "AL": ("原铝产量、电力与氧化铝", "建筑、交通与包装"),
    "AO": ("铝土矿、氧化铝产能", "电解铝开工"),
    "ZN": ("锌精矿与精炼锌", "镀锌板及基建"),
    "PB": ("原生铅及再生铅", "铅酸电池与替换需求"),
    "NI": ("精炼镍、中间品与镍铁", "不锈钢及电池"),
    "SN": ("锡矿与精锡", "电子焊料"),
    "AU": ("矿产金与回收", "首饰、央行与投资"),
    "AG": ("伴生矿与回收", "光伏、电子与投资"),
}
# Unit, change convention and size of a one-factor scenario in those units.
FACTORS = {
    "DFII10": ("percent", "bp", 25.0),
    "DTWEXBGS": ("index_2006_100", "pct", 1.0),
    "DEXCHUS": ("cny_per_usd", "pct", 1.0),
    "VIXCLS": ("index", "points", 5.0),
}


def receipts(db, r):
    day = local_date(r["trade_date"])
    p = r["product"]
    db.create_function("available_cst", 1, _stamp, deterministic=True)
    # Filter an entire exchange batch, never sum a subset that happened to arrive first.
    block = db.execute(
        """select i.warehouse,i.vol,i.pre_vol,i.vol_chg,i.unit,available_cst(v.ingested_at_cst) from v_cn_inventory_dedup i
    left join v_cst_cn_inventory v on v.id=i.id where i.exchange='SHFE' and i.symbol=? and i.inventory_date=?""",
        (p, day),
    ).fetchall()
    if not block:
        return None
    unit = "千克" if p in ("AU", "AG") else "吨"
    if len({x[0] for x in block}) != len(block) or any(
        not wh
        or u != unit
        or not t
        or t > r["as_of"]
        or not all(numeric(y) for y in (v, prev, ch))
        or min(v, prev) < 0
        or abs(v - prev - ch) > 1e-6
        for wh, v, prev, ch, u, t in block
    ):
        return None
    return dict(
        source="v_cn_inventory_dedup+v_cst_cn_inventory",
        known_at=max(x[5] for x in block),
        trade_date=r["trade_date"],
        unit=unit,
        warehouses=len(block),
        volume=fsum(x[1] for x in block),
        change=fsum(x[3] for x in block),
        basis="SHFE registered warrants, never add to weekly inventory",
    )


def history(db, r, anchor):
    if not anchor or anchor["trade_date"] != r["trade_date"]:
        return []
    cal = db.execute(
        "select cal_date,pretrade_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by cal_date desc limit 91",
        (r["trade_date"],),
    ).fetchall()
    if not cal or cal[0][0] != r["trade_date"]:
        return []
    grouped = {}
    for x in _ts(db, r, "fut_daily", "close,vol", anchor["ts_code"], 200):
        grouped.setdefault(x["trade_date"], []).append(x)
    out = []
    for i, (day, _) in enumerate(cal):
        if i and day != cal[i - 1][1]:
            break
        x = exact(grouped.get(day, []), ("close", "vol"))
        if (
            not x
            or not positive(x["close"])
            or not positive(x["vol"])
            or (not i and x["close"] != anchor["close"])
        ):
            break
        out.append(x)
    return out


def delta(later, earlier, unit):
    return 100 * (later / earlier - 1) if unit == "pct" else (later - earlier) * (100 if unit == "bp" else 1)


def fit(pairs, shock):
    n = len(pairs)
    if n < 20:
        return None
    x, y = zip(*pairs)
    mx = fmean(x)
    my = fmean(y)
    xx = fsum((a - mx) ** 2 for a in x)
    yy = fsum((b - my) ** 2 for b in y)
    if min(xx, yy) < 1e-16:
        return None
    xy = fsum((a - mx) * (b - my) for a, b in pairs)
    beta = xy / xx
    return dict(
        n=n,
        beta_pct_per_unit=beta,
        correlation=xy / sqrt(xx * yy),
        shock=shock,
        shock_effect_pct=beta * shock,
    )


def factor(db, r, name, bars, history=None):
    unit, change, shock = FACTORS[name]
    day = local_date(r["trade_date"])
    lower = (dt.date.fromisoformat(day) - dt.timedelta(days=180)).isoformat()
    sample = rows(
        db,
        r,
        "v_cst_fred_series_daily",
        "observation_date,value,units",
        "series_id=? and observation_date>=? and observation_date<?",
        (name, lower, day),
        "observation_date desc,known_at desc",
        400,
    )
    if not sample or len(sample) >= 400:
        return None
    levels = {}
    for x in sample:
        d = x["observation_date"]
        if (
            x["units"] != unit
            or not numeric(x["value"])
            or (change == "pct" and x["value"] <= 0)
            or (d in levels and levels[d] != x["value"])
        ):
            return None
        levels[d] = x["value"]
    if history is not None:
        history[name] = levels
    dates = sorted(levels, reverse=True)
    recent = dates[0]
    age = (dt.date.fromisoformat(day) - dt.date.fromisoformat(recent)).days
    pairs = []
    used = []
    for a, b in zip(bars, bars[1:]):
        d0 = local_date(a["trade_date"])
        d1 = local_date(b["trade_date"])
        if d0 in levels and d1 in levels:
            pairs.append((delta(levels[d0], levels[d1], change), 100 * (a["close"] / b["close"] - 1)))
            used.append(d0)
        if len(pairs) >= 60:
            break
    model = fit(pairs, shock) if age <= 10 else None
    if model:
        model.update(first=used[-1], last=used[0])
    return wrap(
        [*sample, *bars],
        observation_date=recent,
        age_days=age,
        value=levels[recent],
        units=unit,
        change_unit=change,
        change_5obs=delta(levels[recent], levels[dates[5]], change) if len(dates) > 5 and age <= 10 else None,
        paired_sessions=len(pairs),
        sensitivity=model,
    )


def assess(r, save, data, limits, metals, bars):
    p = r["product"]
    supply, demand = TEMPLATES[p]
    balance = data.get("supply_demand")
    prod = data.get("production_proxy")
    day = dt.date.fromisoformat(local_date(r["trade_date"]))

    def age(period):
        if not period:
            return None
        import calendar

        first = dt.date.fromisoformat(period[:7] + "-01")
        return (day - first.replace(day=calendar.monthrange(first.year, first.month)[1])).days

    profile = dict(
        supply_question=supply,
        demand_question=demand,
        physical="published_balance" if balance else "production_only" if prod else "unavailable",
        production_period=prod.get("period_end") if prod else None,
        balance_period=balance.get("period") if balance else None,
        unit=balance["unit"] if balance else prod.get("unit") if prod else None,
        production_region=prod.get("region") if prod else None,
        production_unit=prod.get("unit") if prod else None,
        balance_unit=balance.get("unit") if balance else None,
    )
    if balance:
        gap = balance["refined_production"] - balance["refined_usage"] - balance["refined_balance"]
        profile.update(
            rounding_residual=gap,
            seasonal_sign_disagreement=balance["refined_balance"] * balance["sa_refined_balance"] < 0,
        )
        if abs(gap) > 1.5:
            limits.append("BALANCE_IDENTITY_GAP")
    for k in ("production_period", "balance_period"):
        period = profile[k]
        if period:
            profile[k + "_age_days"] = age(period)
            if age(period) > 120:
                limits.append("STALE_" + k.upper())
    factors = {}
    factor_history = {}
    if metals is not None:
        try:
            w = receipts(metals, r)
            if w:
                save("warrants", w)
        except sqlite3.Error:
            pass
        for name in FACTORS:
            try:
                item = factor(metals, r, name, bars, factor_history)
            except (sqlite3.Error, ValueError, ArithmeticError):
                item = None
            if item:
                factors[name] = item
    if p == "AU":
        from .gold_macro import collect

        collect(metals, r, save, data, limits, bars, factors, factor_history)
    profile["coverage"] = {
        key: key in data
        for key in (
            "supply_demand",
            "production_proxy",
            "weekly_stock",
            "warrants",
            "basis",
            "futures_curve",
            "seat_positioning",
            "realized_volatility",
        )
    }
    profile["missing_factors"] = sorted(set(FACTORS) - set(factors))
    if data or factors:
        data["physical_coverage"] = profile
    if "warrants" not in data:
        limits.append("NO_VERIFIED_SAME_DAY_WARRANTS")
    if factors:
        save(
            "risk_factors",
            wrap(
                factors.values(),
                contract=data.get("future", {}).get("ts_code"),
                series=factors,
                basis="separate contemporaneous OLS on matched adjacent SHFE close returns in percent; US observation dates strictly before valuation date; retrospective, unsynchronized, no causality or additive forecast",
            ),
        )
    if not factors or any(not x["sensitivity"] for x in factors.values()) or profile["missing_factors"]:
        limits.append("INCOMPLETE_FACTOR_SENSITIVITY")
