"""Same-delivery SHFE price associations, distinct from measured silver consumption."""

import math
import re
import sqlite3
from statistics import fmean

from .commodity import local_date, numeric, positive, rows, wrap
from .store import _ts

BACKGROUND = {
    "silver_lbma": (
        "v_cst_macro_market_daily",
        "trade_date",
        "value",
        "metric_key='lbma_silver_usd' AND source='ifind_edb'",
        "usd_per_oz",
    ),
    "silver_slv": (
        "v_cst_precious_etf_holdings",
        "trade_date",
        "holdings_tonnes",
        "fund='SLV' AND metal='silver' AND source='blackrock_slv_product_page'",
        "tonnes",
    ),
    "silver_pmi": (
        "v_cst_cn_macro_series",
        "period_date",
        "value",
        "series_id='CN_PMI_MFG' AND source='tushare'",
        "index",
    ),
}


def regress(changes):
    """OLS with intercept using the two-by-two centered covariance matrix."""

    def center(col):
        avg = fmean(col)
        return [v - avg for v in col]

    y, x, z = map(center, zip(*changes, strict=True))

    def dot(a, b):
        return math.fsum(i * j for i, j in zip(a, b, strict=True))

    xx, zz, yy = dot(x, x), dot(z, z), dot(y, y)
    xy, xz, zy = dot(x, y), dot(x, z), dot(z, y)
    det = xx * zz - xz * xz
    if min(xx, yy, zz) <= 1e-16 or det <= 1e-10 * xx * zz:
        raise ValueError("degenerate metal returns")
    bx, bz = (xy * zz - zy * xz) / det, (zy * xx - xy * xz) / det
    au, cu = xy * xy / (xx * yy), zy * zy / (zz * yy)
    both = (bx * xy + bz * zy) / yy
    if not max(au, cu) - 1e-10 <= both <= 1 + 1e-10:
        raise ValueError("invalid nested fit")
    return dict(au=min(1, au), cu=min(1, cu), both=min(1, both), beta_au=bx, beta_cu=bz)


def paired(db, req):
    anchor = req.get("contract", "")
    if not re.fullmatch(r"AG\d{2}(?:0[1-9]|1[0-2])\.SHF", anchor or "") or anchor != req["symbol"]:
        return None
    day = req["trade_date"]
    calendar = db.execute(
        "select cal_date,pretrade_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by cal_date desc limit 61",
        (day,),
    ).fetchall()
    if not calendar or calendar[0][0] != day or any(a[1] != b[0] for a, b in zip(calendar, calendar[1:])):
        return None
    legs = [m + anchor[2:] for m in ("AG", "AU", "CU")]
    quotes = {}
    for contract in legs:
        for row in _ts(db, req, "fut_daily", "close,vol", contract, 122):
            key = contract, row["trade_date"]
            if key in quotes:
                return None
            quotes[key] = row
    points = []
    refs = []
    for date, _ in calendar:
        bars = [quotes[leg, date] for leg in legs if (leg, date) in quotes]
        if len(bars) != len(legs) or not all(
            positive(r["close"]) and positive(r["vol"]) and r["known_at"] <= req["as_of"] for r in bars
        ):
            break  # do not turn multi-session moves into daily returns
        refs.extend(bars)
        points.append([date, *[r["close"] for r in bars]])
    n = len(points) - 1
    if n < 30:
        return None
    points.reverse()
    ret = [[math.log(b[j] / a[j]) for j in (1, 2, 3)] for a, b in zip(points, points[1:])]
    drop = max(range(n), key=lambda i: abs(ret[i][0]))
    result = dict(
        n=n,
        first=int(points[0][0]),
        last=int(day),
        split=int(points[n // 2][0]),
        drop=int(points[drop + 1][0]),
    )
    for prefix, sample in [
        ("", ret),
        ("early_", ret[: n // 2]),
        ("late_", ret[n // 2 :]),
        ("trim_", ret[:drop] + ret[drop + 1 :]),
    ]:
        fit = regress(sample)
        for key, v in fit.items():
            result[prefix + key] = v
    return wrap(
        refs,
        period=day,
        values=result,
        legs=legs,
        dated_closes=points,
        basis="fixed delivery; adjacent log returns; no demand inference",
    )


def background(db, req, save, limits):
    day = local_date(req["trade_date"])
    for key, (table, period, col, condition, unit) in BACKGROUND.items():
        # Exclude unfinished PMI months, even if a feed misdates a value to the first day.
        end = day[:8] + "01" if key == "silver_pmi" else day
        sign = "<" if key == "silver_pmi" else "<="
        try:
            found = rows(
                db,
                req,
                table,
                f"{period} AS d,{col} AS v",
                f"{condition} AND {period}{sign}?",
                (end,),
                "d DESC,known_at DESC",
                2,
            )
        except sqlite3.OperationalError as exc:
            if "no such column" not in str(exc):
                raise
            found = []
        if not found or not positive(found[0]["v"]) or (len(found) > 1 and found[0]["d"] == found[1]["d"]):
            limits.append("MISSING:" + key)
            continue
        row = found[0]
        save(key, wrap([row], period=row["d"].replace("-", ""), values={unit: row["v"]}))
    limits.append("NO_DIRECT_DATED_INDUSTRIAL_SILVER_OFFTAKE")


def publish(data, symbol, day, cutoff, add):
    for field in (*BACKGROUND, "silver_fit"):
        x = data.get(field)
        if not x:
            continue
        if (
            not x["known_at"]
            or x["known_at"] > cutoff
            or x["period"] > day
            or not x["values"]
            or not all(numeric(v) for v in x["values"].values())
        ):
            raise ValueError("invalid dated silver observation")
        if field == "silver_fit" and (
            x["period"] != day
            or x["legs"] != [m + symbol[2:] for m in ("AG", "AU", "CU")]
            or x["dated_closes"][-1][1] != data["future"]["close"]
        ):
            raise ValueError("silver fit anchor")
        add(field, symbol, x["values"], [x], period=x["period"])
