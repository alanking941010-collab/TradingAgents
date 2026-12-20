"""Supported review profiles, not broker tariffs. Keep the commodity route free of option imports."""

import math
import re
from dataclasses import dataclass

from .store import _stamp


@dataclass(frozen=True)
class MetalSpec:
    name: str
    receipt_unit: str
    lot_key: str
    multiplier: int
    option_side: float
    future_side: float


# Per-side CNY examples for reproducing the marked paths, not execution fees.
PROFILES = {
    "CU": MetalSpec("铜", "吨", "tonnes_per_lot", 5, 15, 75),
    "AL": MetalSpec("铝", "吨", "tonnes_per_lot", 5, 15, 75),
    "AG": MetalSpec("白银", "千克", "kg_per_lot", 15, 15, 75),
    "AU": MetalSpec("黄金", "千克", "grams_per_lot", 1000, 15, 75),
}


def profile(symbol):
    m = re.fullmatch(r"([A-Z]{2})\d{2}(?:0[1-9]|1[0-2])", symbol)
    if not m or m[1] not in PROFILES:
        raise ValueError("no dated panel profile")
    return PROFILES[m[1]]


def dated_receipts(db, request):
    """Require two complete sets and the CST timestamp of every deduplicated warehouse."""
    day = request["trade_date"]
    days = [
        x[0]
        for x in db.execute(
            "select cal_date from raw_trade_cal where exchange='SHFE' and is_open=1 and cal_date<=? order by cal_date desc limit 2",
            (day,),
        )
    ]
    if len(days) != 2 or days[0] != day or request["product"] not in ("AU", "AG", "AL"):
        return None
    spec = PROFILES[request["product"]]
    records = db.execute(
        """select d.trade_date,d.warehouse,d.vol,d.vol_chg,v._ingested_at_cst
        from v_fut_wsr_dedup d left join v_cst_raw_fut_wsr v
        on v.exchange=d.exchange and v.symbol=d.symbol and v.trade_date=d.trade_date
        and v.warehouse=d.warehouse and v.fut_name=d.fut_name and v.unit=d.unit
        and v.vol=d.vol and v.vol_chg=d.vol_chg and v._ingested_at=d._ingested_at
        where d.exchange='SHFE' and d.symbol=? and d.fut_name=? and d.unit=?
        and d.trade_date in (?,?) limit 1001""",
        (request["product"], spec.name, spec.receipt_unit, *days),
    ).fetchall()
    groups = {k: {} for k in days}
    stamps = []
    if not records or len(records) > 1000:
        return None
    for d, warehouse, volume, change, stamp in records:
        at = _stamp(stamp)
        if (
            not warehouse
            or re.search("合计|小计|总计", warehouse)
            or warehouse in groups[d]
            or not at
            or at > request["as_of"]
            or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in (volume, change))
            or volume < 0
        ):
            return None
        stamps.append(at)
        groups[d][warehouse] = (volume, change)
    cur, prev = (groups[k] for k in days)
    if not cur or cur.keys() != prev.keys() or any(v - prev[k][0] != diff for k, (v, diff) in cur.items()):
        return None
    return dict(
        source="v_fut_wsr_dedup+v_cst_raw_fut_wsr",
        trade_date=day,
        known_at=max(stamps),
        unit=spec.receipt_unit,
        warehouses=len(cur),
        volume=sum(v[0] for v in cur.values()),
        change=sum(v[1] for v in cur.values()),
        basis="SHFE registered warrants, not weekly stock",
    )


def precious_receipts(db, request):
    return dated_receipts(db, request) if request["product"] in ("AU", "AG") else None


def gold_receipts(db, request):
    # Preserve the strict gold-only API for existing callers.
    return precious_receipts(db, request) if request["product"] == "AU" else None
