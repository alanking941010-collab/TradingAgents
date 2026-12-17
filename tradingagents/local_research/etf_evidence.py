"""Historic disclosed holdings and separately timestamped ETF price evidence."""

import re
import sqlite3
from math import fsum

from .securities import growth, num, rows, surface, valid_date
from .store import _stamp


def snapshot(db, r, limits):
    cutoff = r["trade_date"]
    symbol = r["symbol"]
    try:
        batch = rows(
            db,
            r,
            "fund_portfolio",
            "end_date,ann_date",
            "ts_code=? AND end_date<=ann_date AND ann_date<=? AND length(end_date)=8 AND length(ann_date)=8",
            (symbol, cutoff),
            "end_date desc,ann_date desc",
            1,
        )
        if not batch:
            limits.append("NO_VISIBLE_HOLDINGS")
            return None
        end, ann = batch[0]["end_date"], batch[0]["ann_date"]
        if not valid_date(end) or not valid_date(ann):
            limits.append("INVALID_HOLDINGS_DATE")
            return None
        block = rows(
            db,
            r,
            "fund_portfolio",
            "symbol,mkv",
            "ts_code=? AND end_date=? AND ann_date=?",
            (symbol, end, ann),
            "symbol,known_at desc",
            10001,
        )
    except sqlite3.Error:
        limits.append("HOLDINGS_SOURCE_UNAVAILABLE")
        return None
    if not block or len(block) > 10000:
        limits.append("HOLDINGS_BATCH_UNVERIFIED")
        return None
    paid = {}
    seen = set()
    known = max(x["known_at"] for x in block)
    for x in block:
        key = x["symbol"]
        mv = x["mkv"]
        if not isinstance(key, str) or not key.strip() or not num(mv) or mv < 0:
            limits.append("HOLDINGS_INVALID")
            return None
        key = key.strip().upper()
        if key in paid and mv != paid[key]:
            limits.append("HOLDINGS_CONFLICT")
            return None
        paid[key] = mv
        seen.add(x["known_at"])
    # Re-ingestion of a subset cannot establish a complete new filing.
    if len(seen) > 1:
        limits.append("HOLDINGS_MIXED_CAPTURE")
        return None
    assets = None
    nav = None
    try:
        tbl, _ = surface(db, "fund_nav")
        cols = {c[1] for c in db.execute("pragma table_info(" + tbl + ")")}
        if "net_asset" in cols:
            fields = "ann_date,net_asset,update_flag" + (
                ",total_netasset" if "total_netasset" in cols else ""
            )
            pair = rows(
                db,
                r,
                "fund_nav",
                fields,
                "ts_code=? AND nav_date=? AND ann_date BETWEEN ? AND ?",
                (symbol, end, end, cutoff),
                "ann_date desc,update_flag desc,known_at desc",
                2,
            )
            if pair and valid_date(pair[0]["ann_date"]):
                nav = pair[0]
                known = max(known, nav["known_at"])
                if (
                    len(pair) > 1
                    and all(nav[k] == pair[1][k] for k in ("ann_date", "update_flag", "known_at"))
                    and nav != pair[1]
                ):
                    limits.append("HOLDINGS_NAV_CONFLICT")
                    return None
                total = nav.get("total_netasset")
                field = "total_netasset" if total is not None else "net_asset"
                if num(nav[field]) and nav[field] > 0:
                    assets = nav[field]
    except sqlite3.Error:
        pass
    if not assets:
        limits.append("PERIOD_NET_ASSETS_REQUIRED")
    total_mv = fsum(paid.values())
    covered = 100 * total_mv / assets if assets else None
    if covered is not None and covered > 100:
        limits.append("HOLDINGS_OVER_NAV")
    holdings = [
        dict(symbol=k, market_value=v, weight_pct=100 * v / assets if assets else None)
        for k, v in sorted(paid.items(), key=lambda q: (-q[1], q[0]))
    ]
    return dict(
        symbol=symbol,
        end_date=end,
        ann_date=ann,
        source=block[0]["source"] + ("+" + nav["source"] if nav else ""),
        known_at=known,
        count=len(holdings),
        duplicate_rows=len(block) - len(holdings),
        net_assets=assets,
        denominator=field if assets else None,
        assets_ann_date=nav["ann_date"] if nav else None,
        covered_pct=covered,
        unexplained_pct=100 - covered if covered is not None and covered <= 100 else None,
        basis="reported holdings / period net assets; residual includes unreported positions, cash and liabilities; not current basket",
        holdings=holdings,
    )


def overlap(a, b, limits):
    if not a or not b or a["end_date"] != b["end_date"]:
        limits.append("COMMON_HOLDINGS_PERIOD_REQUIRED")
        return None
    if any(x["covered_pct"] is None or x["covered_pct"] > 100 for x in (a, b)):
        limits.append("COMPARABLE_WEIGHTS_REQUIRED")
        return None
    left, right = ({v["symbol"]: v["weight_pct"] for v in s["holdings"]} for s in (a, b))
    common = sorted(left.keys() & right.keys())
    return dict(
        source=a["source"] + "+" + b["source"],
        known_at=max(a["known_at"], b["known_at"]),
        end_date=a["end_date"],
        symbols=[a["symbol"], b["symbol"]],
        ann_dates=[a["ann_date"], b["ann_date"]],
        count=len(common),
        common_weight_pct=fsum(min(left[x], right[x]) for x in common),
        basis="sum of minimum disclosed NAV weights, no renormalization; unknown exposures excluded",
    )


def intraday(r, q):
    if (
        not isinstance(q, dict)
        or q.get("symbol") != r["symbol"]
        or not isinstance(q.get("source"), str)
        or not q["source"].strip()
    ):
        return None
    stamps = [q.get(k) for k in ("quote_at", "iopv_at", "observed_at")]
    if not all(
        isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+08:00", v) and _stamp(v) == v
        for v in stamps
    ):
        return None
    at, i_at, seen = stamps
    if at != i_at or at[:10].replace("-", "") != r["trade_date"] or not at <= seen <= r["as_of"]:
        return None
    if not ("09:30:00" <= at[11:19] <= "11:30:00" or "13:00:00" <= at[11:19] <= "15:00:00"):
        return None
    bid, ask, ind = [q.get(k) for k in ("bid", "ask", "iopv")]
    if not all(num(v) and v > 0 for v in (bid, ask, ind)) or bid > ask:
        return None
    return dict(
        at=at,
        known_at=seen,
        bid=bid,
        ask=ask,
        iopv=ind,
        bid_pct=growth(bid, ind),
        ask_pct=growth(ask, ind),
        source=q["source"],
        basis="synchronous indicative prices; execution not established",
    )


def analyze(db, r, save, data, limits, peer, q):
    a = snapshot(db, r, limits)
    if a:
        save("lookthrough", a)
    if peer:
        b = snapshot(db, dict(r, symbol=peer), limits)
        joint = overlap(a, b, limits)
        if joint:
            save("overlap", joint)
    ref = data.get("premium_reference", {})
    match = ref.get("last_matched", {})
    p = data.get("premium_pct")
    cut = r["trade_date"]
    profile = data.get("fund_profile", {})
    cross = bool(
        re.search(
            "QDII|跨境|中韩|港股|纳斯达克|标普|海外|日经|恒生",
            str(profile.get("name", "")) + str(profile.get("benchmark", "")),
            re.I,
        )
        or r["symbol"].startswith(("513", "520"))
    )
    point = intraday(r, q)
    close = f"{cut[:4]}-{cut[4:6]}-{cut[6:]}T15:00:00+08:00"
    if q is not None and not point:
        limits.append("UNVERIFIED_IOPV")
    data["premium_analysis"] = dict(
        close_nav_pct=p,
        known_by_close=p is not None and match["ann_date"] <= cut and match["known_at"] <= close,
        reference_date=match.get("date"),
        reference_pct=match.get("premium_pct"),
        cross_market=cross or None,
        alignment="foreign session and FX timing unverified"
        if cross
        else "calendar match only; venue timing not inferred",
        intraday=point,
        quote_status="INDICATIVE" if point else "NO_SYNCHRONOUS_IOPV",
        basis="same-day close and unit NAV, historical reference kept separate; not an arbitrage return",
    )
    if point:
        save("iopv_observation", point)
