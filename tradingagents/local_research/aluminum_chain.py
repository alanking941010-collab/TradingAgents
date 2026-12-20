"""Dated SHFE AL/AO marks and distinct physical series. Never a plant P&L."""

import datetime as dt
import re

from .commodity import local_date, numeric, positive, rows, wrap
from .store import _ts

# China Galaxy, 2023-09-21, PDF p.20. Illustrative intensity, not a plant observation.
AO_USE = 1.93
KWH = 13500
ANODE_USE = 0.45
FEN = (30, 40, 50)
FIELDS = ("al_inputs", "al_social", "al_export", "al_pmi", "al_premium")


def margin_scenarios(al, ao):
    if not positive(al) or not positive(ao):
        raise ValueError("invalid metal price")
    before_power = al - AO_USE * ao
    return {fen: round(before_power - KWH * fen / 100, 2) for fen in FEN}


def paired(db, r, anchor):
    sym = r.get("contract")
    if not re.fullmatch(r"AL\d{2}(?:0[1-9]|1[0-2])\.SHF", sym or "") or not anchor:
        return None
    feed = "AO" + sym[2:]
    day = r["trade_date"]
    raw = [z for z in _ts(db, r, "fut_daily", "close,vol", feed, 2) if z["trade_date"] == day]
    if len(raw) != 1:
        return None
    for leg, code in ((anchor, sym), (raw[0], feed)):
        if (
            leg["ts_code"] != code
            or leg["trade_date"] != day
            or not positive(leg["close"])
            or not positive(leg["vol"])
            or leg["known_at"] > r["as_of"]
        ):
            return None
    al, ao = anchor["close"], raw[0]["close"]
    # Keep what-if prices and residuals out of measured observations.
    return wrap(
        [anchor, *raw],
        period=day,
        feed=feed,
        unit="CNY/t",
        values=dict(al_close=al, ao_close=ao, delivery=int(sym[2:6])),
    )


def series(db, r, save, limits):
    today = local_date(r["trade_date"])

    def fetch(field, table, period, where, args=(), monthly=False, unit="吨"):
        month = today[:8] + "01"
        cols = f"{period} AS d,value" + (
            ",units AS u" if monthly else ",unit AS u" if field == "al_social" else ""
        )
        cond = where + f" AND {period}" + ("<?" if monthly else "<=?")
        result = rows(
            db, r, table, cols, cond, (*args, month if monthly else today), "d DESC, known_at DESC", 3
        )
        if not result or (field == "al_premium" and result[0]["d"] != today):
            save(field, None)
            return
        pair = result[:2] if field in ("al_export", "al_social") else result[:1]
        if len({x["d"] for x in result}) != len(result) or any(
            x.get("u", unit) != unit or not numeric(x["value"]) or (field != "al_premium" and x["value"] < 0)
            for x in pair
        ):
            limits.append("INVALID:" + field)
            return
        top = dt.date.fromisoformat(pair[0]["d"])
        if monthly and top.day != 1:
            limits.append("INVALID:" + field)
            return
        age = (dt.date.fromisoformat(today) - top).days
        if age > (93 if monthly else 10):
            limits.append("STALE:" + field)
            return
        vals = dict(value=pair[0]["value"])
        if len(pair) == 2:
            prev = dt.date.fromisoformat(pair[1]["d"])
            if (monthly and prev != (top - dt.timedelta(days=1)).replace(day=1)) or (
                not monthly and (top - prev).days > 10
            ):
                pair = pair[:1]
                limits.append("NO_COMPARABLE_PRIOR:" + field)
            else:
                vals.update(
                    previous=pair[1]["value"],
                    previous_day=int(prev.strftime("%Y%m%d")),
                    change=vals["value"] - pair[1]["value"],
                )
        save(field, wrap(pair, period=top.strftime("%Y%m%d"), values=vals, unit=unit))

    fetch(
        "al_social",
        "v_cst_cn_social_inventory",
        "inventory_date",
        "series_id='CN_AL_SOCIAL_INVENTORY' AND metal='AL' AND region='CN' AND source='ifind_edb'",
    )
    fetch(
        "al_export",
        "v_cst_cn_macro_series",
        "period_date",
        "series_id='CN_EXPORT_QTY_UNWROUGHT_AL' AND source='ifind_edb' AND frequency='monthly'",
        monthly=True,
    )
    fetch(
        "al_pmi",
        "v_cst_cn_macro_series",
        "period_date",
        "series_id='CN_PMI_MFG' AND source='tushare' AND frequency='monthly'",
        monthly=True,
        unit="index",
    )
    fetch(
        "al_premium",
        "v_cst_macro_market_daily",
        "trade_date",
        "metric_key='al_spot_premium_shanghai' AND source='ifind_edb' AND metric='premium'",
        unit="CNY/t",
    )


def publish(data, symbol, day, cut, add):
    for field in FIELDS:
        row = data.get(field)
        if not row:
            continue
        v = row["values"]
        period = row["period"]
        unit = {"al_inputs": "CNY/t", "al_premium": "CNY/t", "al_pmi": "index"}.get(field, "吨")
        if (
            row.get("unit") != unit
            or not row.get("known_at")
            or row["known_at"] > cut
            or not re.fullmatch(r"\d{8}", period)
            or period > day
            or not all(numeric(x) for x in v.values())
        ):
            raise ValueError("aluminum source mismatch")
        if field in ("al_inputs", "al_premium") and period != day:
            raise ValueError("stale aluminum price")
        if field in ("al_pmi", "al_export") and period[:6] >= day[:6]:
            raise ValueError("unfinished month")
        if field == "al_inputs" and (
            row.get("feed") != "AO" + symbol[2:]
            or v["delivery"] != int(symbol[2:6])
            or data["future"]["close"] != v["al_close"]
        ):
            raise ValueError("alumina month mismatch")
        if "previous" in v and (
            v["previous_day"] >= int(period) or abs(v["value"] - v["previous"] - v["change"]) > 1e-6
        ):
            raise ValueError("aluminum comparison mismatch")
        add(field, symbol, v, [row], period=period)
    prod = data.get("production_proxy")
    if (
        prod
        and prod.get("unit") == "kt"
        and prod.get("region") == "China (Estimated)"
        and prod["known_at"] <= cut
        and prod["period_end"] <= local_date(day)
    ):
        period = prod["period_end"].replace("-", "")
        add(
            "al_output",
            symbol,
            dict(
                kt=prod["value"],
                age_days=(
                    dt.date.fromisoformat(local_date(day)) - dt.date.fromisoformat(prod["period_end"])
                ).days,
            ),
            [prod],
            period=period,
        )
