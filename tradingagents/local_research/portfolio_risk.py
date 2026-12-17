"""Local portfolio risk, using one common sample and a fixed snapshot of share counts."""

import re
from collections import defaultdict
from math import fsum, isfinite, sqrt
from statistics import fmean

from .store import _ts

WINDOWS = (60, 20)
TRADING_DAYS = 252
TRIGGERS = re.compile(
    r"相关|协方差|风险|波动|集中度|主题|压力|再平衡|减仓|调仓|穿透|杠杆|融资敞口|AI硬件", re.I
)


def requested(question):
    return bool(TRIGGERS.search("".join(question.split())))


def returns_panel(db, req, positions):
    """Price / exchange comparable previous close. Never forward fill a missing or halted session."""
    if len(positions) > 200:
        return None, "RISK_UNIVERSE_TOO_LARGE"
    # Do not infer sessions from the holdings: a whole missing day would disappear.
    if not db.execute("select 1 from sqlite_master where name='raw_trade_cal'").fetchone():
        return None, "TRADING_CALENDAR_UNAVAILABLE"
    sessions = db.execute(
        "select cal_date, pretrade_date from raw_trade_cal where exchange='SSE' and is_open=1 and cal_date<=? order by cal_date desc limit ?",
        (req["trade_date"], max(WINDOWS)),
    ).fetchall()
    if not sessions or sessions[0][0] != req["trade_date"]:
        return None, "RISK_END_DATE_MISSING"
    ordered = []
    for i, (date, prevday) in enumerate(sessions):
        if i and sessions[i - 1][1] and sessions[i - 1][1] != date:
            break
        if date in ordered:
            return None, "AMBIGUOUS_TRADING_CALENDAR"
        ordered.append(date)
    series = {}
    latest = {}
    sources = set()
    invalid = set()
    for code, p in positions.items():
        table = "fund_daily" if p["kind"] == "etf" else "daily"
        rows = _ts(db, req, table, "close,pre_close,vol", code, max(WINDOWS) + 1)
        seen = set()
        series[code] = {}
        for row in rows:
            t = row["trade_date"]
            if t not in ordered:
                continue
            sources.add(row["source"])
            latest[t] = max(latest.get(t, ""), row["known_at"])
            if t in seen:
                invalid.add(t)
            seen.add(t)
            close, prev, vol = row["close"], row["pre_close"], row["vol"]
            if not all(isinstance(x, (int, float)) and isfinite(x) and x > 0 for x in (close, prev, vol)):
                invalid.add(t)
                continue
            series[code][t] = close / prev - 1
    complete = []
    for t in ordered:
        if t in invalid or not all(t in s for s in series.values()):
            break
        complete.append(t)
    if len(complete) < min(WINDOWS):
        return None, "INSUFFICIENT_ALIGNED_RETURNS"
    complete.reverse()
    return dict(
        dates=complete,
        known_at=max(latest[t] for t in complete),
        sources=sorted(sources),
        columns=[[series[c][t] for t in complete] for c in positions],
    ), None


def covariance(columns):
    centered = []
    for col in columns:
        m = fmean(col)
        centered.append([x - m for x in col])
    scale = TRADING_DAYS / (len(columns[0]) - 1)
    return [[fsum(a * b for a, b in zip(x, y)) * scale for y in centered] for x in centered]


def exposure(cov, w):
    marginal = [fsum(x * y for x, y in zip(row, w)) for row in cov]
    var = fsum(x * y for x, y in zip(marginal, w))
    if var <= 1e-20:
        return {"vol": 0.0, "contribution": None, "risk_share": None}
    sigma = sqrt(var)
    pieces = [a * b / sigma for a, b in zip(w, marginal)]
    return {"vol": sigma, "contribution": pieces, "risk_share": [v / sigma for v in pieces]}


def window(panel, n, w, codes, positions):
    cov = covariance([x[-n:] for x in panel["columns"]])
    vol = [sqrt(row[i]) for i, row in enumerate(cov)]
    correlation = [
        [max(-1.0, min(1.0, x / (vol[i] * vol[j]))) if vol[i] and vol[j] else None for j, x in enumerate(row)]
        for i, row in enumerate(cov)
    ]
    pairs = [
        {"a": codes[i], "b": codes[j], "rho": correlation[i][j]}
        for i in range(len(codes))
        for j in range(i)
        if correlation[i][j] is not None
    ]
    risk = exposure(cov, w)
    by_sector = defaultdict(float)
    if risk["risk_share"] is not None:
        for code, share in zip(codes, risk["risk_share"]):
            by_sector[positions[code]["sector"]] += share
    return dict(
        n=n,
        first=panel["dates"][-n],
        last=panel["dates"][-1],
        annual_cov=cov,
        correlation=correlation,
        asset_vol=vol,
        highest_pairs=sorted(pairs, key=lambda x: x["rho"], reverse=True)[:5],
        sector_risk_share=dict(by_sector),
        **risk,
    )


def concentration(w, labels):
    weights = defaultdict(float)
    for val, label in zip(w, labels):
        weights[label] += val
    hhi = fsum(x * x for x in weights.values())
    return dict(
        weights=dict(weights),
        top=max(weights.values(), default=0),
        hhi=hhi,
        effective_groups=1 / hhi if hhi else None,
    )


def theme_exposure(obj, codes, positions, w):
    # One broad proxy per security; never infer a fund's constituents or AI share from its name.
    labels = []
    exact = defaultdict(float)
    unknown = 0.0
    tagged = 0
    for row, c, value in zip(obj["positions"], codes, w):
        sector = positions[c]["sector"].strip()
        label = sector.split("/")[0]
        if label.startswith("半导体"):
            label = "半导体"
        labels.append(label or "未分类")
        tags = row.get("theme_weights", {})
        if not isinstance(tags, dict) or any(
            not isinstance(k, str)
            or not k.strip()
            or isinstance(v, bool)
            or not isfinite(float(v))
            or not 0 <= float(v) <= 1
            for k, v in tags.items()
        ):
            raise ValueError("INVALID_THEME_WEIGHTS")
        total = fsum(float(x) for x in tags.values())
        if total > 1 + 1e-12:
            raise ValueError("OVERLAPPING_THEME_WEIGHTS")
        if tags:
            tagged += 1
        for theme, fraction in tags.items():
            exact[theme] += value * float(fraction)
        unknown += value * max(0, 1 - total)
    return dict(
        proxy=concentration(w, labels),
        basis="snapshot sector prefixes; semiconductor equipment grouped with semiconductors; not constituent look-through",
        declared_weights=dict(exact),
        declared_rows=tagged,
        unknown_weight=unknown,
        covered_weight=max(0, 1 - unknown),
    ), labels


def stressed(mv, bal, loss_fraction):
    loss = mv * loss_fraction
    after = mv - loss
    nav = bal.get("net_assets")
    cash = bal.get("cash")
    debt = bal.get("financing_debt")
    post_nav = nav - loss if nav is not None else None
    liabilities = bal.get("total_liabilities", debt)
    coverage = (
        (after + cash + bal.get("other_assets", 0)) / liabilities
        if cash is not None and liabilities and liabilities > 0
        else None
    )
    return dict(
        loss_fraction=loss_fraction,
        loss_cny=round(loss, 2),
        market_after=round(after, 2),
        net_assets_after=round(post_nav, 2) if post_nav is not None else None,
        net_loss_fraction=loss / nav if nav and nav > 0 else None,
        leverage_after=after / post_nav if post_nav and post_nav > 0 else None,
        nonpositive_equity=post_nav <= 0 if post_nav is not None else None,
        simple_asset_to_debt=coverage,
    )


def financing(out, weights):
    mark = out["valuation"]
    mv = mark["market_value"]
    snap = out["snapshot_balance"]
    same = out["positions_asof"] == mark["trade_date"]
    b = snap if same else {}
    shocks = (0.05, 0.10, 0.20, 0.30)
    result = {
        "mark_date": mark["trade_date"],
        "basis": b.get("basis", "no_same_day_balance"),
        "uniform": [stressed(mv, b, x) for x in shocks],
        "sector_down_20pct": {sector: stressed(mv, b, 0.2 * w) for sector, w in weights.items()},
        "zero_equity_drawdown": None,
        "rate_plus_100bp_30d_cny": None,
    }
    if b.get("net_assets") is not None and 0 < b["net_assets"] <= mv:
        result["zero_equity_drawdown"] = b["net_assets"] / mv
    if b.get("financing_debt") is not None:
        result["rate_plus_100bp_30d_cny"] = round(b["financing_debt"] * 0.01 * 30 / 365, 2)
    if not same and snap.get("market_value") and snap.get("net_assets") is not None:
        result["historical_snapshot_only"] = dict(
            date=snap["date"],
            basis=snap["basis"],
            uniform=[stressed(snap["market_value"], snap, x) for x in shocks],
        )
    return result


def capped(w, cap):
    if len(w) * cap < 1 - 1e-12:
        return None
    left = set(range(len(w)))
    target = [0.0] * len(w)
    remaining = 1.0
    while left:
        mass = fsum(w[i] for i in left)
        scaled = {i: remaining * w[i] / mass if mass > 0 else remaining / len(left) for i in left}
        over = {i for i in left if scaled[i] > cap + 1e-14}
        if not over:
            for i in left:
                target[i] = scaled[i]
            break
        for i in over:
            target[i] = cap
        remaining = 1 - fsum(target)
        left -= over
    return target


def compare(w, codes, sectors, labels, cov, market, policy):
    """Frictionless fully invested weight comparisons; charges shown separately, never orders."""
    if not isinstance(policy, dict) or set(policy) - {"target_weights", "cap", "cost_bps"}:
        raise ValueError("INVALID_REBALANCE_POLICY")

    def number(v):
        if isinstance(v, bool) or not isfinite(float(v)):
            raise ValueError("INVALID_REBALANCE_POLICY")
        return float(v)

    cap = number(policy.get("cap", 0.15))
    cost = number(policy.get("cost_bps", 0))
    if not 0 < cap <= 1 or not 0 <= cost <= 10000:
        raise ValueError("INVALID_REBALANCE_POLICY")
    candidates = {"current": w, "equal_weight": [1 / len(w)] * len(w), "capped": capped(w, cap)}
    if "target_weights" in policy:
        custom = policy["target_weights"]
        if not isinstance(custom, dict) or set(custom) != set(codes):
            raise ValueError("TARGET_UNIVERSE_MISMATCH")
        candidates["specified"] = [number(custom[c]) for c in codes]
    result = {}
    for key, tw in candidates.items():
        if tw is None:
            result[key] = {"status": "INFEASIBLE_CAP"}
            continue
        if any(a < 0 or a > 1 for a in tw) or abs(fsum(tw) - 1) > 1e-10:
            raise ValueError("INVALID_TARGET_SUM")
        delta = [a - b for a, b in zip(tw, w)]
        buys = fsum(max(0, x) for x in delta) * market
        sales = -fsum(min(0, x) for x in delta) * market
        risk = exposure(cov, tw) if cov else None
        result[key] = dict(
            status="ILLUSTRATIVE",
            weights=tw,
            delta_weight=delta,
            one_way_turnover=fsum(abs(v) for v in delta) / 2,
            buys_cny=round(buys, 2),
            sales_cny=round(sales, 2),
            separate_cost_cny=round((buys + sales) * cost / 10000, 2),
            hhi=fsum(v * v for v in tw),
            top3=fsum(sorted(tw, reverse=True)[:3]),
            sector=concentration(tw, sectors),
            theme_proxy=concentration(tw, labels),
            risk=risk,
        )
    return dict(
        cap=cap,
        cost_bps_per_side=cost,
        scenarios=result,
        basis="continuous fully invested weights; no lot rounding, fees shown separately",
    )


def analyze(packet, obj, pos, panel, error):
    out = packet["data"]
    val = out["valuation"]
    limits = packet["limits"]
    if not val:
        return
    codes = list(pos)
    w = [pos[c]["weight_mv"] for c in codes]
    sectors = [pos[c]["sector"] for c in codes]
    theme, labels = theme_exposure(obj, codes, pos, w)
    sector = concentration(w, sectors)
    stats = {}
    risk = dict(
        codes=codes,
        market_weights=w,
        industry=sector,
        theme=theme,
        windows=stats,
        stress=financing(out, sector["weights"]),
        basis="fixed securities MV weights; close/pre_close - 1; arithmetic daily returns, sample covariance x252",
    )
    out["portfolio_risk"] = risk
    if panel:
        packet["sources"].append(
            dict(
                field="aligned_returns",
                source="+".join(panel["sources"]),
                known_at=panel["known_at"],
                trade_date=panel["dates"][-1],
            )
        )
        risk["dates"] = panel["dates"]
        for n in WINDOWS:
            if len(panel["dates"]) >= n:
                stats[str(n)] = window(panel, n, w, codes, pos)
        if "60" not in stats:
            limits.append("SHORT_WINDOW_ONLY")
    else:
        limits.append(error or "RETURNS_UNAVAILABLE")
    chosen = stats.get("60") or stats.get("20")
    risk["comparison_window"] = chosen["n"] if chosen else None
    if chosen and chosen["risk_share"] is None:
        limits.append("ZERO_PORTFOLIO_VARIANCE")
    risk["rebalance"] = compare(
        w,
        codes,
        sectors,
        labels,
        chosen["annual_cov"] if chosen else None,
        val["market_value"],
        obj.get("rebalance", {}),
    )
    if theme["unknown_weight"] > 1e-10:
        limits.append("THEME_LOOKTHROUGH_INCOMPLETE")
