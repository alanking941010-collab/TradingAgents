"""Gold-only inputs. No quotes outside the requested information set enter the public cards."""

import re
import sqlite3
from bisect import bisect_left
from datetime import date
from math import fsum, sqrt

from .commodity import local_date, numeric, rows, wrap
from .metal_risk import FACTORS, delta

# The untrusted raw descriptions are never placed in a model prompt.
SERIES = {
    "DFII10": "real_yield_pct",
    "DTWEXBGS": "broad_usd_index",
    "DEXCHUS": "cny_per_usd",
    "VIXCLS": "vix_points",
}
MARKETS = {
    "gold_lbma": (
        "v_cst_macro_market_daily",
        "trade_date",
        "value as usd_per_oz",
        "metric_key='lbma_gold_pm_usd' and source='ifind_edb'",
        "LBMA.PM",
    ),
    "gold_comex": (
        "v_cst_daily_prices",
        "trade_date",
        "settle as usd_per_oz",
        "source='cme_official_bulletin' and price_type='official_settle' and currency='USD' and contract_code=?",
        "CME.settle",
    ),
    "gold_gld": (
        "v_cst_precious_etf_holdings",
        "trade_date",
        "holdings_tonnes",
        "fund='GLD' and metal='gold' and source='spdr_gld_archive'",
        "SPDR.GLD",
    ),
    "gold_cot": (
        "v_cst_cftc_cot",
        "report_date",
        "noncommercial_long,noncommercial_short,open_interest",
        "market='gold' and report_type='disaggregated_futures_only' and source='cftc_disagg_hist'",
        "CFTC.noncommercial",
    ),
}


def fit(x, y):
    """Intercept OLS via centered orthogonal projection; reject constant or collinear inputs."""
    n = len(y)
    if n < 20 or len(x) != n or not x[0] or n <= len(x[0]) + 1:
        raise ValueError("insufficient observations")

    def center(v):
        mu = fsum(v) / n
        return [t - mu for t in v]

    def dot(a, b):
        return fsum(s * t for s, t in zip(a, b))

    target = center(y)
    variance = dot(target, target)
    if variance < 1e-16:
        raise ValueError("constant outcome")
    axes = []
    for column in zip(*x):
        v = center(column)
        scale = dot(v, v)
        for u in axes:
            weight = dot(v, u)
            v = [s - weight * t for s, t in zip(v, u)]
        norm = sqrt(dot(v, v))
        if norm <= 1e-10 * max(1, sqrt(scale)):
            raise ValueError("singular factors")
        axes.append([s / norm for s in v])
    r2 = min(1.0, fsum(dot(target, u) ** 2 for u in axes) / variance)
    return r2, 1 - (1 - r2) * (n - 1) / (n - len(axes) - 1)


def paired(bars, levels):
    """Never slide over missing SHFE sessions. Compare only identical response rows."""
    if not all(levels.get(k) for k in SERIES):
        raise ValueError("missing series")
    common = sorted(set.intersection(*(set(levels[k]) for k in SERIES)))
    samples = []
    for end, start in zip(bars, bars[1:]):
        a, b = (local_date(bar["trade_date"]) for bar in (start, end))
        if a not in common or b not in common:
            continue
        i, j = bisect_left(common, a), bisect_left(common, b)
        if not 0 < i < j:
            continue
        samples.append((a, b, common[i - 1], common[j - 1], 100 * (end["close"] / start["close"] - 1)))
        if len(samples) == 60:
            break
    target = [x[-1] for x in samples]
    results = {}
    for label, offset in [("same", 0), ("prior", 2)]:
        matrix = [
            [delta(levels[k][row[offset + 1]], levels[k][row[offset]], FACTORS[k][1]) for k in SERIES]
            for row in samples
        ]
        results[label + "_r2"], results[label + "_adj"] = fit(matrix, target)
        if not offset:
            results["real_usd_r2"] = fit([v[:2] for v in matrix], target)[0]
    return dict(
        n=len(samples),
        first=int(samples[-1][1].replace("-", "")),
        last=int(samples[0][1].replace("-", "")),
        **results,
    ), [v[:4] for v in samples]


def market(db, request, key, contract):
    table, when, fields, filt, label = MARKETS[key]
    params = []
    if key == "gold_comex":
        match = re.fullmatch(r"AU(\d{2})(0[1-9]|1[0-2])\.SHF", contract)
        if not match:
            return None
        month = "20" + match[1] + match[2]
        params.append("COMEX_GC_" + month)
        label += "." + month
    params.append(local_date(request["trade_date"]))
    found = rows(
        db,
        request,
        table,
        when + " as observation_date," + fields,
        filt + " and " + when + "<=?",
        params,
        when + " desc, known_at desc",
        3,
    )
    if not found:
        return None
    item = found[0]
    stamp = item["observation_date"]
    if date.fromisoformat(stamp).isoformat() != stamp or (
        len(found) > 1 and found[1]["observation_date"] == stamp
    ):
        return None
    values = {k: v for k, v in item.items() if k not in ("known_at", "observation_date", "source")}
    if not all(numeric(v) and v >= 0 for v in values.values()):
        return None
    if key == "gold_cot":
        if (
            values["open_interest"] <= 0
            or max(values["noncommercial_long"], values["noncommercial_short"]) > values["open_interest"]
        ):
            return None
        values["net_lots"] = values["noncommercial_long"] - values["noncommercial_short"]
    elif min(values.values()) <= 0:
        return None
    if key == "gold_comex":
        values["delivery_yyyymm"] = int(month)
    return dict(
        source=table + "." + label, known_at=item["known_at"], period=stamp.replace("-", ""), values=values
    )


def collect(db, request, save, data, limits, bars, factors, history):
    contract = data.get("future", {}).get("ts_code", "")
    if not contract.startswith("AU"):
        return
    for k, unit in SERIES.items():
        f = factors.get(k)
        if not f:
            limits.append("GOLD_MISSING:" + k)
            continue
        values = {unit: f["value"], "age_days": f["age_days"]}
        if f["sensitivity"]:
            s = f["sensitivity"]
            values.update(
                n=s["n"],
                beta=s["beta_pct_per_unit"],
                r2=s["correlation"] ** 2,
                first=int(s["first"].replace("-", "")),
                last=int(s["last"].replace("-", "")),
            )
        save(
            "gold_" + k,
            dict(
                source=f["source"] + "." + k,
                known_at=f["known_at"],
                period=f["observation_date"].replace("-", ""),
                values=values,
            ),
        )
    for key in MARKETS:
        try:
            obs = market(db, request, key, contract) if db is not None else None
        except sqlite3.OperationalError as exc:
            if "no such" not in str(exc).lower():
                raise
            obs = None
        except (TypeError, ValueError):
            obs = None
        if obs:
            save(key, obs)
        else:
            limits.append("GOLD_MISSING:" + key)
    try:
        if len(factors) != 4 or any(not f["sensitivity"] for f in factors.values()):
            raise ValueError("stale or incomplete")
        stats, dates = paired(bars, history)
    except (ValueError, ArithmeticError):
        limits.append("GOLD_PAIRED_FIT_UNAVAILABLE")
    else:
        save(
            "gold_fit",
            wrap(
                factors.values(),
                period=str(stats["last"]),
                values=stats,
                paired_dates=dates,
                basis="same vs prior common US observation; not synchronized or causal",
            ),
        )
    limits.append("GOLD_ASYNC_DESCRIPTIVE_ONLY")


def publish(data, symbol, day, cutoff, add):
    for k in [*MARKETS, *("gold_" + s for s in SERIES), "gold_fit"]:
        row = data.get(k)
        if not row:
            continue
        if not (
            row["known_at"] <= cutoff
            and row["period"] <= day
            and row["values"]
            and all(numeric(v) for v in row["values"].values())
        ):
            raise ValueError("invalid dated gold observation")
        add(k, symbol, row["values"], [row], period=row["period"])
