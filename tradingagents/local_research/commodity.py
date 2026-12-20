"""Local SHFE commodity evidence, independent of any options warehouse."""

import datetime as dt
import re
import sqlite3
from collections import defaultdict
from math import isfinite, log, sqrt
from statistics import mean, stdev

from .store import _select, _ts

BASE = {"CU", "AL", "ZN", "PB", "NI", "SN"}
BALANCES = (
    "refined_production",
    "refined_usage",
    "refined_balance",
    "sa_refined_balance",
    "refined_balance_adj_bonded",
)


def numeric(x):
    return isinstance(x, (int, float)) and isfinite(x)


def positive(x):
    return numeric(x) and x > 0


def rows(db, r, table, fields, cond, params, order, limit=20, stamp="ingested_at_cst"):
    # All callers pass module-owned SQL fragments; the query parameters carry user values.
    if not db.execute("select 1 from sqlite_master where name=?", (table,)).fetchone():
        return []
    return _select(db, table, fields, cond, params, order, r, stamp=stamp, limit=limit)


def exact(rows, cols):
    if not rows or any(tuple(x[k] for k in cols) != tuple(rows[0][k] for k in cols) for x in rows):
        return None
    return rows[0]


def local_date(d):
    return dt.datetime.strptime(d, "%Y%m%d").date().isoformat()


def wrap(items, **fields):
    return dict(
        source="+".join(sorted({i["source"] for i in items})),
        known_at=max(i["known_at"] for i in items),
        **fields,
    )


def month(code, product, year):
    m = re.fullmatch(product + r"(\d{2})(0[1-9]|1[0-2])\.SHF", code or "")
    if m is None:
        return None
    y = int(m[1]) + year // 100 * 100
    if y < year - 50:
        y += 100
    if y > year + 50:
        y -= 100
    return f"{y:04d}-{m[2]}"


def matched_rv(db, r, anchor, n):
    """Use n log returns of the fixed listed month; never splice, pad or relabel."""
    if not 2 <= n <= 504 or anchor["trade_date"] != r["trade_date"]:
        return None
    calendar = db.execute(
        "select cal_date,pretrade_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by cal_date desc limit ?",
        (r["trade_date"], n + 1),
    ).fetchall()
    if (
        len(calendar) != n + 1
        or calendar[0][0] != r["trade_date"]
        or any(x[1] != y[0] for x, y in zip(calendar, calendar[1:]))
    ):
        return None
    bars = _ts(db, r, "fut_daily", "close,vol", anchor["ts_code"], n + 1)
    if (
        len(bars) != n + 1
        or bars[0]["close"] != anchor["close"]
        or any(
            row["trade_date"] != cal[0] or not positive(row["close"]) or not positive(row["vol"])
            for row, cal in zip(bars, calendar)
        )
    ):
        return None
    returns = [log(x["close"] / y["close"]) for x, y in zip(bars, bars[1:])]
    return wrap(
        bars,
        trade_date=r["trade_date"],
        first=bars[-1]["trade_date"],
        contract=anchor["ts_code"],
        observations=n,
        annualization=252,
        value=stdev(returns) * sqrt(252),
        basis="same delivery close-to-close sample stdev; backward-looking",
    )


def futures_details(db, r, save, data, limits):
    future = data.get("future")
    product = r["product"]
    date = r["trade_date"]
    chain = _select(
        db,
        "raw_fut_daily",
        "ts_code,trade_date,close,oi,vol",
        "trade_date=? and ts_code glob ?",
        (date, product + "[0-9][0-9][0-9][0-9].SHF"),
        "ts_code,known_at desc",
        r,
        limit=100,
    )
    grouped = defaultdict(list)
    for x in chain:
        delivery = month(x["ts_code"], product, int(date[:4]))
        if delivery and delivery >= local_date(date)[:7]:
            grouped[delivery].append(x)
    curve = []
    ambiguous = []
    for delivery, candidates in sorted(grouped.items()):
        x = exact(candidates, ("close", "oi", "vol"))
        if x is None:
            ambiguous.append(delivery)
            continue
        if positive(x["close"]) and positive(x["oi"]) and positive(x["vol"]):
            curve.append(dict(x, delivery_month=delivery))
    if ambiguous:
        limits.append("AMBIGUOUS_FUTURES_CURVE")
    if curve:
        spreads = [
            {"near": a["ts_code"], "far": b["ts_code"], "near_minus_far": a["close"] - b["close"]}
            for a, b in zip(curve, curve[1:])
        ]
        signs = {1 if x["near_minus_far"] > 0 else -1 if x["near_minus_far"] < 0 else 0 for x in spreads} - {
            0
        }
        shape = (
            "insufficient"
            if not spreads
            else "backwardation"
            if signs == {1}
            else "contango"
            if signs == {-1}
            else "mixed"
            if signs
            else "flat"
        )
        save(
            "futures_curve",
            wrap(
                curve,
                trade_date=date,
                contracts=curve,
                spreads=spreads,
                shape=shape,
                unit=price_unit(product),
                basis="SHFE traded close, excludes ambiguous or untraded rows",
                complete=not ambiguous,
            ),
        )
        if len(curve) < 2:
            limits.append("CURVE_NEEDS_TWO_CONTRACTS")
    else:
        limits.append("NO_REQUEST_DAY_CURVE")
    if not future or future["trade_date"] != date:
        return
    try:
        calendar = db.execute(
            "select cal_date,pretrade_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by cal_date desc limit 21",
            (date,),
        ).fetchall()
    except sqlite3.Error:
        limits.append("SHFE_CALENDAR_UNAVAILABLE")
        return
    if not calendar or calendar[0][0] != date:
        limits.append("NO_REQUEST_DAY_CALENDAR")
        return
    table = _ts(db, r, "fut_daily", "close,oi,vol", future["ts_code"], 61)
    bars = defaultdict(list)
    for x in table:
        bars[x["trade_date"]].append(x)
    hist = []
    for index, (d, _) in enumerate(calendar):
        if index and calendar[index - 1][1] != d:
            break
        row = exact(bars[d], ("close", "oi", "vol"))
        if not row or not all(positive(row[k]) for k in ("close", "oi", "vol")):
            break
        hist.append(row)
    if not hist or any(hist[0][k] != future[k] for k in ("close", "oi", "vol")):
        return
    windows = {str(n): matched_rv(db, r, future, n) for n in (5, 20, 60)}
    available = [x for x in windows.values() if x]
    if available:
        save(
            "realized_volatility",
            wrap(available, trade_date=date, contract=future["ts_code"], windows=windows),
        )
    signals = {}
    witness = []
    for n in (1, 5, 20):
        if len(hist) <= n:
            continue
        now, prev = hist[0], hist[n]
        signals[str(n)] = {
            "from_date": prev["trade_date"],
            "price_change_pct": 100 * (now["close"] / prev["close"] - 1),
            "oi_change_lots": now["oi"] - prev["oi"],
        }
        witness.extend(hist[: n + 1])
    if not signals:
        limits.append("INSUFFICIENT_SAME_CONTRACT_HISTORY")
        return
    save(
        "futures_trend",
        wrap(
            witness,
            trade_date=date,
            contract=future["ts_code"],
            windows=signals,
            close_vs_mean20_pct=100 * (future["close"] / mean(x["close"] for x in hist[:20]) - 1)
            if len(hist) >= 20
            else None,
            basis="same listed contract, contiguous SHFE sessions, close-to-close; price/OI change does not identify buyers",
        ),
    )


def price_unit(p):
    return "CNY/g" if p == "AU" else "CNY/kg" if p == "AG" else "CNY/t"


def weekly_stock(db, r, save, limits):
    cols = "report_date,symbol,stock,stock_chg,unit"
    sample = rows(
        db,
        r,
        "v_cst_shfe_weekly_stock",
        cols,
        "exchange='SHFE' AND symbol=? AND row_kind='total' AND report_date<=?",
        (r["product"], local_date(r["trade_date"])),
        "report_date DESC,known_at DESC",
        32,
    )
    dates = sorted({x["report_date"] for x in sample}, reverse=True)
    if not dates:
        save("weekly_stock", None)
        return
    day = dates[0]
    selected = exact([x for x in sample if x["report_date"] == day], ("stock", "stock_chg", "unit"))
    if selected is None or not numeric(selected["stock"]) or selected["stock"] < 0 or not selected["unit"]:
        limits.append("INVALID_OR_AMBIGUOUS_WEEKLY_STOCK")
        return
    if len(dates) > 1:
        previous = exact([x for x in sample if x["report_date"] == dates[1]], ("stock", "unit"))
        if previous and numeric(previous["stock"]) and previous["unit"] == selected["unit"]:
            selected.update(
                previous_report_date=dates[1],
                previous_stock=previous["stock"],
                computed_change=selected["stock"] - previous["stock"],
            )
            selected["known_at"] = max(selected["known_at"], previous["known_at"])
            if (
                numeric(selected["stock_chg"])
                and abs(selected["computed_change"] - selected["stock_chg"]) > 0.01
            ):
                limits.append("WEEKLY_STOCK_CHANGE_MISMATCH")
    selected["age_calendar_days"] = (
        dt.date.fromisoformat(local_date(r["trade_date"])) - dt.date.fromisoformat(day)
    ).days
    if selected["age_calendar_days"] > 10:
        limits.append("STALE_WEEKLY_STOCK")
    save("weekly_stock", selected)


def balances(db, r, save, limits):
    if r["product"] == "CU":
        sample = rows(
            db,
            r,
            "v_cst_icsg_observations",
            "release_key,release_date,period_end,series_key,value,unit",
            "source='icsg_public' AND dataset='monthly_balance' AND region='world' AND period_type='month' AND value_kind='reported' AND unit='kt_cu' AND release_date<=? AND period_end<=? AND series_key IN (?,?,?,?,?)",
            (local_date(r["trade_date"]), local_date(r["trade_date"])[:7], *BALANCES),
            "period_end DESC,release_date DESC,release_key DESC,known_at DESC",
            80,
        )
        if sample:
            top = sample[0]
            keys = {
                x["release_key"]
                for x in sample
                if x["period_end"] == top["period_end"] and x["release_date"] == top["release_date"]
            }
            same = [
                x
                for x in sample
                if x["period_end"] == top["period_end"]
                and x["release_key"] == top["release_key"]
                and x["release_date"] == top["release_date"]
            ]
            items = {k: exact([x for x in same if x["series_key"] == k], ("value",)) for k in BALANCES}
            if len(keys) == 1 and all(x and numeric(x["value"]) for x in items.values()):
                save(
                    "supply_demand",
                    wrap(
                        items.values(),
                        period=top["period_end"],
                        release_date=top["release_date"],
                        release_key=top["release_key"],
                        unit="kt_cu",
                        geography="world",
                        basis="ICSG reported monthly vintage; alternative balance definitions kept separate",
                        **{k: x["value"] for k, x in items.items()},
                    ),
                )
            else:
                limits.append("INCOMPLETE_OR_CONFLICTING_ICSG_RELEASE")
    selector = {
        "CU": ("CU", "refined_copper_production", "CN", "ifind_edb"),
        "AL": (
            "aluminum",
            "primary_aluminium_production",
            "China (Estimated)",
            "iai_alvis_primary_aluminium_production",
        ),
    }.get(r["product"])
    if selector:
        sample = rows(
            db,
            r,
            "v_cst_industrial_production_monthly",
            "period_end,metric,region,value,unit",
            "metal=? AND metric=? AND region=? AND source=? AND period_end<=?",
            (*selector, local_date(r["trade_date"])),
            "period_end DESC,known_at DESC",
            12,
        )
        if sample:
            prod = exact([x for x in sample if x["period_end"] == sample[0]["period_end"]], ("value", "unit"))
            if prod and positive(prod["value"]):
                save("production_proxy", dict(prod, basis="production only; no demand subtraction"))


def spot(db, r, save):
    p = r["product"]
    day = r["trade_date"]
    if p in BASE:
        key = f"cn_{p.lower()}_spot_changjiang"
        sample = rows(
            db,
            r,
            "v_cst_macro_market_daily",
            "trade_date AS spot_date,metric_key,value",
            "metric_key=? AND trade_date=? AND source='ifind_edb' AND metric='spot_price'",
            (key, local_date(day)),
            "known_at DESC",
            10,
        )
        result = exact(sample, ("value",))
        if result and positive(result["value"]):
            save(
                "spot",
                dict(
                    result,
                    trade_date=day,
                    provider="ifind_edb",
                    unit=price_unit(p),
                    basis="Changjiang quote average",
                ),
            )


def precious_spot(db, r, save):
    p = r["product"]
    code = {"AU": "Au99.99", "AG": "Ag(T+D)"}.get(p)
    if not code:
        return
    sample = rows(
        db,
        r,
        "v_cst_raw_sge_daily",
        "trade_date,ts_code,close,vol,amount,price_avg" if p == "AG" else "trade_date,ts_code,close",
        "ts_code=? AND trade_date=?",
        (code, r["trade_date"]),
        "known_at DESC",
        10,
        "_ingested_at_cst",
    )
    result = exact(sample, ("close",))
    if result and positive(result["close"]):
        # Tushare stores this Ag(T+D) feed in CNY/g; convert to the SHFE quote unit.
        if p == "AG":
            # SGE Ag(T+D) volume uses kg. Reject changes in provider scale rather than emit a 1000x basis.
            if (
                not all(positive(result[k]) for k in ("vol", "amount", "price_avg"))
                or abs(result["amount"] / result["vol"] - 1000 * result["price_avg"]) > 1.01
            ):
                save("spot", None)
                return
        value = result["close"] * (1000 if p == "AG" else 1)
        save(
            "spot",
            dict(
                result,
                value=value,
                unit=price_unit(p),
                basis="SGE deferred price proxy" if p == "AG" else "SGE spot close",
            ),
        )


def positioning(db, r, save, data, limits):
    f = data.get("future")
    if not f or f["trade_date"] != r["trade_date"] or not positive(f["oi"]):
        return
    contract = f["ts_code"].split(".")[0]
    day = local_date(r["trade_date"])
    sample = rows(
        db,
        r,
        "v_cst_cn_position_rank",
        "broker,long_hld,short_hld",
        "exchange='SHFE' AND source='tushare_fut_holding' AND symbol=? AND trade_date=?",
        (contract, day),
        "broker,known_at DESC",
        160,
    )
    if not sample:
        return
    grouped = defaultdict(list)
    for x in sample:
        if x["broker"] and not re.search("合计|小计|总计|会员/境外", x["broker"]):
            grouped[x["broker"]].append(x)
    single = [exact(x, ("long_hld", "short_hld")) for x in grouped.values()]
    if any(x is None for x in single):
        limits.append("SEAT_ROWS_CONFLICT")
        return
    longs = [x["long_hld"] for x in single if positive(x["long_hld"])]
    shorts = [x["short_hld"] for x in single if positive(x["short_hld"])]
    if len(longs) != 20 or len(shorts) != 20 or max(sum(longs), sum(shorts)) > f["oi"]:
        limits.append("SEAT_TOP20_COVERAGE_INVALID")
        return
    save(
        "seat_positioning",
        wrap(
            [f, *single],
            trade_date=r["trade_date"],
            contract=f["ts_code"],
            long_lots=sum(longs),
            short_lots=sum(shorts),
            net_lots=sum(longs) - sum(shorts),
            oi_lots=f["oi"],
            net_share_pct=100 * (sum(longs) - sum(shorts)) / f["oi"],
            basis="same contract top-20 seats; directional proxy, includes hedgers",
        ),
    )


def metals_details(db, r, save, data, limits):
    calls = {
        "inventory": lambda: weekly_stock(db, r, save, limits),
        "balance": lambda: balances(db, r, save, limits),
        "spot": lambda: spot(db, r, save),
        "positioning": lambda: positioning(db, r, save, data, limits),
    }
    for name, fn in calls.items():
        try:
            fn()
        except (sqlite3.Error, ValueError):
            limits.append("COMMODITY_SOURCE_UNAVAILABLE:" + name)


def commodity_view(r, save, data, limits):
    f = data.get("future")
    s = data.get("spot")
    curve = data.get("futures_curve")
    day = r["trade_date"]
    p = r["product"]
    if s and s["trade_date"] == day and s["unit"] == price_unit(p):
        anchors = {}
        if f and f["trade_date"] == day and positive(f["close"]) and positive(f["vol"]):
            anchors["anchor"] = f
        if curve and curve["complete"]:
            anchors["nearest"] = curve["contracts"][0]
        if anchors:
            save(
                "basis",
                wrap(
                    [s, *anchors.values()],
                    trade_date=day,
                    unit=s["unit"],
                    spot_basis=s["basis"],
                    spot=s["value"],
                    legs={
                        k: dict(
                            contract=a["ts_code"],
                            futures_close=a["close"],
                            spot_minus_futures=s["value"] - a["close"],
                        )
                        for k, a in anchors.items()
                    },
                    basis="same business date; different spot quote time possible; indicative, not quoted premium",
                ),
            )
    if "basis" not in data:
        limits.append("SAME_DAY_BASIS_UNAVAILABLE")
    if "supply_demand" not in data:
        limits.append("OBSERVED_PHYSICAL_BALANCE_UNAVAILABLE")
    if "seat_positioning" not in data:
        limits.append("DATED_SEAT_PROXY_UNAVAILABLE")
    if "futures_trend" not in data:
        limits.append("SAME_CONTRACT_TREND_UNAVAILABLE")
    bullish = []
    bearish = []
    context = []
    witness = []

    def signal(key, val, up, down):
        if numeric(val) and val != 0:
            (bullish if val > 0 else bearish).append(
                dict(field=key, value=val, label=up if val > 0 else down)
            )

    t = data.get("futures_trend")
    if t:
        witness.append(t)
        for n in ("5", "20"):
            if n in t["windows"]:
                signal(
                    "futures_" + n + "d_close_pct",
                    t["windows"][n]["price_change_pct"],
                    "同合约上涨",
                    "同合约下跌",
                )
    stock = data.get("weekly_stock")
    if stock and stock["age_calendar_days"] <= 10 and "WEEKLY_STOCK_CHANGE_MISMATCH" not in limits:
        witness.append(stock)
        chg = stock.get("computed_change", stock.get("stock_chg"))
        if numeric(chg):
            signal("inventory_draw", -chg, "周库存减少", "周库存增加")
    if curve and curve["complete"] and curve["shape"] in ("backwardation", "contango"):
        witness.append(curve)
        context.append(
            {
                "field": "curve_shape",
                "value": curve["shape"],
                "label": "近期结构；可能含交割溢价、库存和持仓因素",
            }
        )
    balance = data.get("supply_demand")
    if balance:
        witness.append(balance)
        context.append(
            {
                "field": "monthly_balance",
                "value": balance["refined_balance"],
                "period": balance["period"],
                "label": "滞后月报；季调与保税口径单列",
            }
        )
    if witness:
        save(
            "direction_evidence",
            wrap(
                witness,
                bullish=bullish,
                bearish=bearish,
                context=context,
                assessment="mixed"
                if bullish and bearish
                else "positive_evidence"
                if bullish
                else "negative_evidence"
                if bearish
                else "insufficient",
                basis="descriptive dated evidence, no causal inference or trading decision",
            ),
        )
