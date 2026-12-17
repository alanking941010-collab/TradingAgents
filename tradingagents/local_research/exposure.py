"""Disclosed security exposures. No extrapolation from an ETF name or benchmark."""

import sqlite3
from collections import defaultdict
from math import fsum, isclose

from .etf_evidence import snapshot
from .portfolio import decimal
from .store import _select


def classifications(db, req, codes):
    industries = {}
    baskets = defaultdict(set)
    sources = []
    for offset in range(0, len(codes), 300):
        seq = codes[offset : offset + 300]
        placeholders = ",".join("?" for _ in seq)
        try:
            result = _select(
                db,
                "v_cst_raw_stock_basic",
                "ts_code,industry",
                f"ts_code in ({placeholders}) and list_date<=?",
                (*seq, req["trade_date"]),
                "known_at desc",
                req,
                stamp="_ingested_at_cst",
                limit=5000,
            )
            if result and len(result) < 5000:
                for x in result:
                    if x["industry"]:
                        industries.setdefault(x["ts_code"], x["industry"])
                sources.append(
                    dict(
                        field="industry_reference",
                        source=result[0]["source"],
                        known_at=max(x["known_at"] for x in result),
                    )
                )
        except sqlite3.Error:
            pass
        try:
            result = _select(
                db,
                "v_cst_raw_kpl_concept_cons",
                "con_code as ts_code,name as con_name,ts_code as con_code",
                f"trade_date=? and con_code in ({placeholders})",
                (req["trade_date"], *seq),
                "known_at desc",
                req,
                stamp="_ingested_at_cst",
                limit=30000,
            )
            if result and len(result) < 30000:
                for x in result:
                    if x["con_name"] and x["con_code"]:
                        baskets[x["ts_code"]].add(x["con_name"])
                sources.append(
                    dict(
                        field="same_day_concepts",
                        source=result[0]["source"],
                        known_at=max(x["known_at"] for x in result),
                    )
                )
        except sqlite3.Error:
            pass
    return industries, baskets, sources


def decompose(db, req, obj, pos, packet):
    out = packet["data"]
    limits = packet["limits"]
    market = out.get("valuation")
    if not market:
        return
    paths = defaultdict(dict)
    funds = []
    unresolved = {}
    direct = {}
    tags = {}
    mapping = obj.get("security_themes", {})
    if not isinstance(mapping, dict):
        raise ValueError("INVALID_SECURITY_THEMES")
    for row in obj["positions"]:
        key = row["code"]
        p = pos[key]
        w = p["weight_mv"]
        if p["kind"] == "stock":
            direct[key] = w
            if row.get("theme_weights"):
                tags[key] = row["theme_weights"]
            continue
        gaps = []
        s = snapshot(db, dict(req, symbol=key), gaps)
        valid = (
            s
            and s["covered_pct"] is not None
            and 0 <= s["covered_pct"] <= 100
            and "HOLDINGS_OVER_NAV" not in gaps
        )
        used = 0
        if valid:
            for h in s["holdings"]:
                if h["weight_pct"] > 0:
                    paths[h["symbol"]][key] = w * h["weight_pct"] / 100
            used = w * s["covered_pct"] / 100
        if s:
            packet["sources"].append(
                dict(field="constituents:" + key, source=s["source"], known_at=s["known_at"])
            )
        unresolved[key] = max(0, w - used)
        funds.append(
            dict(
                code=key,
                weight=w,
                attributed=used,
                unresolved=unresolved[key],
                end_date=s["end_date"] if s else None,
                ann_date=s["ann_date"] if s else None,
                coverage_pct=s["covered_pct"] if valid else None,
                limits=gaps,
            )
        )
    codes = sorted(set(direct) | set(paths))
    industries, baskets, src = classifications(db, req, codes)
    packet["sources"].extend(src)
    sec = []
    by_ind = defaultdict(float)
    by_theme = defaultdict(float)
    concept = defaultdict(float)
    for code in codes:
        explicit = direct.get(code, 0)
        via = paths.get(code, {})
        indirect = fsum(via.values())
        w = explicit + indirect
        group = industries.get(code)
        if group:
            by_ind[group] += w
        for label in baskets.get(code, ()):
            concept[label] += w
        splits = mapping.get(code, tags.get(code, {}))
        if (
            not isinstance(splits, dict)
            or any(not k.strip() or decimal(v) < 0 for k, v in splits.items())
            or sum(decimal(x) for x in splits.values()) > 1
        ):
            raise ValueError("INVALID_SECURITY_THEMES")
        for name, pct in splits.items():
            by_theme[name] += w * float(pct)
        sec.append(
            dict(
                code=code,
                direct=explicit,
                via_etf=via,
                indirect=indirect,
                combined=w,
                industry=group,
                theme_weights={k: float(v) for k, v in splits.items()},
            )
        )
    sec.sort(key=lambda r: (-r["combined"], r["code"]))
    missing = fsum(unresolved.values())
    identified = fsum(x["combined"] for x in sec)
    if not isclose(1.0, missing + identified, abs_tol=1e-10, rel_tol=0):
        raise ValueError("EXPOSURE_MASS_MISMATCH")

    def summary(values):
        return dict(
            weights=dict(sorted(values.items(), key=lambda x: (-x[1], x[0]))),
            unknown=max(0, 1 - fsum(values.values())),
        )

    if missing > 1e-10:
        limits.append("UNDISCLOSED_ETF_EXPOSURE")
    periods = sorted({x["end_date"] for x in funds if x["attributed"]})
    if len(periods) > 1:
        limits.append("MIXED_ETF_PERIODS")
    out["underlying_exposure"] = dict(
        securities=sec,
        funds=funds,
        periods=periods,
        identified_weight=identified,
        unresolved_weight=missing,
        direct_and_fund=[x["code"] for x in sec if x["direct"] and x["indirect"]],
        multiple_funds=[x["code"] for x in sec if len(x["via_etf"]) > 1],
        direct_fund_overlap=fsum(min(x["direct"], x["indirect"]) for x in sec),
        industry=summary(by_ind),
        allocated_themes=summary(by_theme),
        overlapping_concepts=dict(
            weights=dict(sorted(concept.items(), key=lambda x: (-x[1], x[0]))),
            unclassified_weight=max(0, 1 - fsum(x["combined"] for x in sec if baskets.get(x["code"]))),
            basis="KPL tags on valuation date, nonexclusive; do not sum",
        ),
        basis="fraction of securities market value, frozen quantities at valuation close using disclosed ETF NAV weights; industry reference as available by cutoff",
    )
