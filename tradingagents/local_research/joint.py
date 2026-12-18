"""Dated, local multi-instrument evidence. Keep each source and falsifier explicit."""

import math
import re
import statistics
from contextlib import closing

from .commodity import positive
from .request import FUT
from .store import _connect, _select, _ts


def holders(db, r, save, limits):
    table = "v_cst_raw_top10_floatholders" if r["subject"] == "float_holders" else "v_cst_raw_top10_holders"
    filters = "ts_code=? and end_date<=ann_date and ann_date<=?"
    args = (r["symbol"], r["trade_date"])
    raw = _select(
        db,
        table,
        "ann_date,end_date,holder_name,hold_amount,hold_ratio,hold_float_ratio",
        filters,
        args,
        "end_date desc,ann_date desc,hold_amount desc",
        r,
        stamp="_ingested_at_cst",
        limit=80,
    )
    if not raw:
        limits.append("NO_VISIBLE_HOLDERS")
        return
    rows = [x for x in raw if (x["end_date"], x["ann_date"]) == (raw[0]["end_date"], raw[0]["ann_date"])]
    if len({x["holder_name"] for x in rows}) != len(rows) or len(rows) > 10:
        limits.append("HOLDER_BATCH_CONFLICT")
        return
    if len(rows) < 10:
        limits.append("PARTIAL_HOLDER_LIST")
    save(
        r["subject"],
        dict(
            source=table,
            known_at=max(x["known_at"] for x in rows),
            end_date=rows[0]["end_date"],
            ann_date=rows[0]["ann_date"],
            rows=rows,
        ),
    )


def panel(db, r, ticker, kind, count=60):
    market = "SHFE" if kind == "commodity" else "SSE"
    n = r.get("sessions", count)
    start = r.get("start_date", "19000101")
    end = r["trade_date"]
    dates = [
        x[0]
        for x in db.execute(
            "select cal_date from raw_trade_cal where exchange=? and is_open=1 and cal_date between ? and ? order by cal_date desc limit ?",
            (market, start, end, 752 if "start_date" in r else n + 1),
        )
    ]
    if not dates or dates[0] != end or len(dates) > 751 or ("start_date" not in r and len(dates) != n + 1):
        return None
    name = {"commodity": "fut_daily", "equity": "daily", "etf": "fund_daily"}[kind]
    raw = _ts(db, r, name, "close,vol" if kind == "commodity" else "close,pre_close", ticker, len(dates) + 5)
    points = {}
    for row in raw:
        d = row["trade_date"]
        if d < dates[-1]:
            continue
        if (
            d in points
            or not positive(row["close"])
            or not positive(row["vol"] if kind == "commodity" else row["pre_close"])
        ):
            return None
        points[d] = row
    if len(dates) < 2 or any(d not in points for d in dates):
        return None
    returns = {
        a: points[a]["close"] / (points[b]["close"] if kind == "commodity" else points[a]["pre_close"]) - 1
        for a, b in zip(dates, dates[1:])
    }
    return dict(
        source=raw[0]["source"],
        known_at=max(x["known_at"] for x in points.values()),
        ticker=ticker,
        start=dates[-1],
        end=end,
        n=len(returns),
        returns=returns,
        close=points[end]["close"],
        change_pct=100 * (math.prod(1 + x for x in returns.values()) - 1),
        rv=statistics.stdev(returns.values()) * math.sqrt(252) if len(returns) > 1 else None,
    )


def one_window(db, r, save, data, limits):
    if r.get("relation"):
        return
    kind = r["modules"][0]
    ticker = r["symbol"]
    if kind == "commodity":
        ticker = data.get("future", {}).get("ts_code")
    obs = panel(db, r, ticker, kind) if ticker and kind in ("commodity", "equity", "etf") else None
    if obs:
        save("requested_window", obs)
    else:
        limits.append("REQUESTED_WINDOW_INCOMPLETE")


def stress(packet):
    q = packet["question"]
    m = re.search(r"(?:下跌|跌幅|回撤|跌|下挫)\s*(\d+(?:\.\d+)?)\s*[%％]", q)
    if not m:
        return packet
    data = packet["data"]
    exp = data.get("underlying_exposure")
    val = data.get("valuation")
    loss = float(m[1]) / 100
    if packet["status"] == "NEEDS_INPUT":
        return packet
    if not exp or not val or not 0 < loss <= 1:
        packet["limits"].append("NEED_THEME_EXPOSURE_AND_VALID_SHOCK")
        packet["status"] = "NEEDS_INPUT"
        return packet
    bucket = exp["allocated_themes"]
    keys = [k for k in bucket["weights"] if k.upper().replace(" ", "") in q.upper().replace(" ", "")]
    exact = [
        k
        for k in keys
        if not any(k != v and k.upper().replace(" ", "") in v.upper().replace(" ", "") for v in keys)
    ]
    keys = exact
    if len(keys) != 1:
        packet["limits"].append("EXACT_ALLOCATED_THEME_REQUIRED")
        packet["status"] = "LIMITED"
        return packet
    w = bucket["weights"][keys[0]]
    nav = val.get("net_assets") if data["credit_reconciliation"]["applies_to_valuation"] else None
    low, high = [round(val["market_value"] * loss * x, 2) for x in (w, w + bucket["unknown"])]
    data["theme_stress"] = dict(
        theme=keys[0],
        decline=loss,
        known_weight=w,
        unassigned_weight=bucket["unknown"],
        loss_cny=[low, high],
        nav_loss_pct=[100 * low / nav, 100 * high / nav] if nav and nav > 0 else None,
        basis="other exposures flat; unassigned weight 0 to 100% exposed; frozen quantities",
    )
    if not nav or nav <= 0 or bucket["unknown"] > 0:
        packet["limits"].append("SCENARIO_BOUNDS_ONLY")
        packet["status"] = "LIMITED"
    return packet


def joint(r, data, limits, sources):
    from .store import research

    names = r["targets"]
    relation = r["relation"]
    legs = {}
    panels = {}
    options = "options" in r["modules"]
    if relation == "fund_overlap":
        p = research("", r["as_of"], trade_date=r["trade_date"], symbol=names[0], compare_etf=names[1])
        data.update(p["data"])
        sources.extend(p["sources"])
        limits.extend(p["limits"])
        if "overlap" not in data:
            limits.append("NO_MATCHED_HOLDINGS")
        if options:
            limits.append("ETF_OPTION_CHAIN_NEEDED")
        return
    for symbol in names:
        p = research(
            "IV" if options and FUT.fullmatch(symbol) else "",
            r["as_of"],
            trade_date=r["trade_date"],
            symbol=symbol,
            iv_mode=r.get("iv_mode", "auto"),
        )
        kind = p["modules"][0]
        d = p["data"]
        leg = d.get("future" if kind == "commodity" else "price") or {}
        sources.extend(dict(x, leg=symbol) for x in p["sources"])
        legs[symbol] = dict(
            status=p["status"],
            limits=p["limits"],
            observations={
                k: d[k]
                for k in (
                    "price",
                    "future",
                    "financials",
                    "valuation",
                    "basis",
                    "futures_curve",
                    "supply_demand",
                    "direction_evidence",
                    "risk_factors",
                    "volatility",
                    "contract_rv",
                )
                if k in d
            },
        )
        if leg.get("trade_date") != r["trade_date"] or not positive(leg.get("close")):
            limits.append("EXACT_DAY_REQUIRED:" + symbol)
            continue
        if options and FUT.fullmatch(symbol) and not d.get("volatility", {}).get("legs_verified"):
            limits.append("IV_EVIDENCE_REQUIRED:" + symbol)
            limits.extend(symbol + ":" + x for x in p["limits"] if "IV_" in x or "MISMATCH" in x)
        if relation != "calendar_spread" or "sessions" in r or "start_date" in r:
            with closing(_connect("TUSHARE")) as db:
                series = panel(db, r, leg.get("ts_code", symbol), kind)
            if not series:
                limits.append("UNALIGNED_WINDOW:" + symbol)
                continue
            panels[symbol] = series
            sources.append(
                dict(leg=symbol, field="return_window", source=series["source"], known_at=series["known_at"])
            )
    data["legs"] = legs
    if any(x.startswith("EXACT_DAY_REQUIRED") for x in limits):
        return
    if relation == "calendar_spread":
        left, right = [legs[k]["observations"]["future"] for k in names]
        if [left["ts_code"], right["ts_code"]] != names or not all(
            positive(x.get("vol")) for x in (left, right)
        ):
            limits.append("TRADED_LEGS_REQUIRED")
            return
        data["calendar_spread"] = dict(
            left=names[0],
            right=names[1],
            left_minus_right=left["close"] - right["close"],
            price_basis="same-day listed closes, quoted units",
        )
        if len(panels) != 2:
            return
    data["windows"] = {k: {a: b for a, b in v.items() if a != "returns"} for k, v in panels.items()}
    pairs = []
    for i, x in enumerate(names):
        for y in names[i + 1 :]:
            if x not in panels or y not in panels:
                continue
            if relation == "equity_commodity" and bool(FUT.fullmatch(x)) == bool(FUT.fullmatch(y)):
                continue
            a, b = (y, x) if FUT.fullmatch(y) and not FUT.fullmatch(x) else (x, y)
            left, right = panels[a]["returns"], panels[b]["returns"]
            dates = sorted(set(left) & set(right))
            if len(dates) < 20 or len(left) != len(right) or len(dates) != len(left):
                limits.append("PAIRED_SESSIONS_REQUIRED")
                continue
            u = [left[k] for k in dates]
            v = [right[k] for k in dates]
            if not min(statistics.pvariance(u), statistics.pvariance(v)):
                limits.append("ZERO_VARIANCE")
                continue
            coef = statistics.linear_regression(u, v).slope
            corr = statistics.correlation(u, v)
            half = len(u) // 2
            halves = [
                statistics.linear_regression(aa, bb).slope if statistics.pvariance(aa) > 0 else None
                for aa, bb in [(u[:half], v[:half]), (u[half:], v[half:])]
            ]
            shock = re.search(r"(上涨|下跌)\s*(\d+(?:\.\d+)?)\s*[%％]", r["question"])
            pct = (
                (1 if shock[1] == "上涨" else -1) * float(shock[2])
                if shock and len([k for k in names if FUT.fullmatch(k)]) == 1
                else None
            )
            pairs.append(
                dict(
                    x=a,
                    y=b,
                    n=len(u),
                    beta=coef,
                    correlation=corr,
                    half_betas=halves,
                    sign_stable=all(z is not None and z * coef > 0 for z in halves),
                    shock_pct=pct,
                    conditional_return_pct=coef * pct if pct is not None else None,
                )
            )
    data["joint_analysis"] = dict(
        pairs=pairs,
        basis="historical return sensitivity; split-half reversal challenges stability; no causal cost attribution",
        falsifier="re-estimate on non-overlapping observations; test pass-through and common equity market exposure",
    )
    if relation == "equity_commodity":
        limits.append("COST_SHARE_HEDGE_AND_PASS_THROUGH_REQUIRED")
    if relation == "metal_basket":
        data["factor_comparison"] = {
            k: {
                f: x["sensitivity"]
                for f, x in leg["observations"].get("risk_factors", {}).get("series", {}).items()
            }
            for k, leg in legs.items()
        }
        if any(len(row) != 4 or not all(row.values()) for row in data["factor_comparison"].values()):
            limits.append("FACTOR_EVIDENCE_INCOMPLETE")
        if re.search("抵消|对冲", r["question"]):
            limits.append("NOTIONALS_REQUIRED_FOR_NET_RISK")


def contrast(r, data, limits):
    signals = {}
    f = data.get("future") or {}
    legs = data.get("basis", {}).get("legs", {})
    if not isinstance(f, dict) or f.get("trade_date") != r["trade_date"]:
        limits.append("NO_CURRENT_CONTRAST")
        return
    premium = legs.get("anchor", {}).get("spot_minus_futures")
    stock = data.get("weekly_stock", {}).get("computed_change")
    trend = data.get("futures_trend", {}).get("windows", {}).get("5", {}).get("price_change_pct")
    if premium is not None:
        signals["spot_minus_futures"] = premium
    if (
        stock is not None
        and data["weekly_stock"].get("age_calendar_days", 999) <= 10
        and "WEEKLY_STOCK_CHANGE_MISMATCH" not in limits
    ):
        signals["weekly_draw"] = -stock
    if trend is not None:
        signals["five_day_return_pct"] = trend
    spreads = data.get("futures_curve", {}).get("spreads", [])
    if spreads and data.get("futures_curve", {}).get("complete"):
        signals["front_spread"] = spreads[0]["near_minus_far"]
    if "升水扩大" in r["question"]:
        limits.append("BASIS_CHANGE_NEEDS_PRIOR_MATCH")
    if re.search("未来|预测", r["question"]) and re.search("背离|预测|未来方向", r["question"]):
        limits.append("NO_VALIDATED_FORWARD_FORECAST")
    if len(signals) < 2 and re.search("背离|反证|如何理解|供需矛盾", r["question"]):
        limits.append("LIMITED_EVIDENCE_FOR_CONTRAST")
    data["contrast"] = dict(
        metrics=signals,
        opposing=any(x > 0 for x in signals.values()) and any(x < 0 for x in signals.values()),
        positive=[k for k, v in signals.items() if v > 0],
        negative=[k for k, v in signals.items() if v < 0],
        alternatives=["近月偏紧与终端需求偏弱可以同时出现", "交割、仓单迁移或现货采价时差也可改变价差"],
        falsifiers=[
            "若同月现货基差和近远月价差回落，则削弱近端偏紧解释",
            "若库存持续下降且同合约价格转强，则削弱需求偏弱解释",
        ],
        volatility="价格方向不能推出未来实现波动率；检验需独立的未来波动率标签",
    )
