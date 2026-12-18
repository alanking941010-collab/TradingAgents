"""Point-in-time listed securities analytics. SQL identifiers are from fixed maps only."""

import datetime as dt
import math
import sqlite3
from collections import defaultdict
from statistics import median

from .store import FIELDS, _select, _stamp, _ts

EXTRA = {
    "income": ("oper_cost", "n_income"),
    "cashflow": ("c_pay_acq_const_fiolta",),
    "balancesheet": ("money_cap", "total_cur_assets", "total_cur_liab"),
}
ANN_FIELDS = {
    "forecast": "type,p_change_min,p_change_max",
    "express": "revenue,n_income",
    "dividend": "div_proc,cash_div_tax,imp_ann_date",
}


def valid_date(x):
    try:
        return (
            isinstance(x, str) and len(x) == 8 and dt.datetime.strptime(x, "%Y%m%d").strftime("%Y%m%d") == x
        )
    except ValueError:
        return False


def num(x):
    return type(x) in (int, float) and math.isfinite(x)


def ratio(a, b):
    return a / b if num(a) and num(b) and b > 0 else None


def growth(a, b):
    v = ratio(a, b)
    return (v - 1) * 100 if v is not None else None


def diff(a, b):
    return a - b if num(a) and num(b) else None


def surface(db, name):
    if name not in {
        *FIELDS,
        *ANN_FIELDS,
        "fina_indicator",
        "stock_basic",
        "bak_basic",
        "daily_basic",
        "fund_basic",
        "fund_portfolio",
        "fund_nav",
        "fund_daily",
    }:
        raise ValueError("unapproved table")
    for prefix, stamp in [("v_cst_raw_", "_ingested_at_cst"), ("raw_", "_ingested_at")]:
        table = prefix + name
        if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
            return table, stamp
    raise sqlite3.OperationalError("missing surface")


def rows(db, r, name, fields, condition, params, order, limit=160):
    table, stamp = surface(db, name)
    return _select(db, table, fields, condition, params, order, r, stamp=stamp, limit=limit)


def financial_rows(db, r, k, annual=False, *, revisions=None):
    table, stamp = surface(db, k)
    code = r["symbol"]
    key = "ts_code"
    if code.endswith(".BJ"):
        table = "v_raw_" + k + "_canonical"
        stamp = "_ingested_at"
        key = "canonical_ts_code"
        if not db.execute("select 1 from sqlite_master where name=?", (table,)).fetchone():
            raise sqlite3.OperationalError("canonical view unavailable")
    cols = {x[1] for x in db.execute("pragma table_info(" + table + ")")}
    selected = ",".join([FIELDS[k]] + [c for c in EXTRA[k] if c in cols])
    d = r["trade_date"]
    release = "coalesce(nullif(f_ann_date,''),ann_date)"
    res = _select(
        db,
        table,
        "ts_code,end_date,update_flag,ann_date," + release + " as released," + selected,
        key
        + "=? AND report_type='1' AND end_date<=? AND "
        + release
        + "<=? AND (ann_date is null or ann_date='' or ann_date<=?)"
        + (" AND substr(end_date,5)='1231'" if annual else ""),
        (code, d, d, d),
        "end_date desc,released desc,update_flag desc,known_at desc",
        r,
        stamp=stamp,
        limit=1001,
    )
    if len(res) > 1000:
        raise sqlite3.OperationalError("version cap exceeded")
    groups = defaultdict(list)
    values = {}
    blocked = set()
    for row in res:
        end = row["end_date"]
        pub = row["released"]
        if (
            not valid_date(end)
            or end[4:] not in ("0331", "0630", "0930", "1231")
            or not valid_date(pub)
            or pub < end
            or (row["ann_date"] and not valid_date(row["ann_date"]))
        ):
            continue
        if revisions is not None and row not in groups[end]:
            groups[end].append(row)
        if end in blocked:
            continue
        old = values.get(end)
        if not old:
            values[end] = row
        elif all(old[x] == row[x] for x in ("released", "update_flag", "known_at")) and any(
            old[c] != row[c] for c in selected.split(",")
        ):
            values.pop(end)
            blocked.add(end)
    if revisions is not None:
        for period, versions in groups.items():
            if len(versions) > 1:
                revisions.append(dict(table=k, end=period, ambiguous=period in blocked, versions=versions))
    return values, blocked


def statement(db, r, k, annual=False):
    hist, bad = financial_rows(db, r, k, annual)
    return hist.get(max(set(hist) | bad, default=""))


def quarterly(hist, end, field):
    v = hist.get(end, {}).get(field)
    if end.endswith("0331"):
        return v
    before = end[:4] + {"0630": "0331", "0930": "0630", "1231": "0930"}[end[4:]]
    return diff(v, hist.get(before, {}).get(field))


def financials(hist, limits):
    inc = hist["income"]
    bal = hist["balancesheet"]
    cf = hist["cashflow"]
    t = max(inc)
    year = str(int(t[:4]) - 1)
    prior = year + t[4:]
    fy = year + "1231"
    a = inc[t]
    b = inc.get(prior, {})
    cash = cf.get(t, {})
    assets = bal.get(t, {})
    if not cash or not assets or any(max(s, default="") != t for s in (bal, cf)):
        limits.append("STATEMENT_PERIOD_MISMATCH")
    if not b:
        limits.append("NO_PRIOR_YEAR_PERIOD")

    def ttm(table, col):
        if t.endswith("1231"):
            return table.get(t, {}).get(col)
        now = table.get(t, {}).get(col)
        delta = diff(table.get(fy, {}).get(col), table.get(prior, {}).get(col))
        return now + delta if num(now) and num(delta) else None

    out = {"period": t, "prior": prior, "currency": "CNY", "ytd": {}, "quarter": {}, "ttm": {}}
    for name, h, col in [
        ("revenue", inc, "revenue"),
        ("parent_profit", inc, "n_income_attr_p"),
        ("operating_cash", cf, "n_cashflow_act"),
    ]:
        now = h.get(t, {}).get(col)
        prev = h.get(prior, {}).get(col)
        q = quarterly(h, t, col)
        last = quarterly(h, prior, col)
        out["ytd"][name] = {"amount": now, "prior_amount": prev, "yoy_pct": growth(now, prev)}
        out["quarter"][name] = {"amount": q, "prior_amount": last, "yoy_pct": growth(q, last)}
        out["ttm"][name] = ttm(h, col)
        if any(v is None for v in (now, prev, q, last, out["ttm"][name])):
            limits.append("INCOMPLETE_SERIES:" + name)
    out["quality"] = {
        "gross_margin": ratio(diff(a["revenue"], a.get("oper_cost")), a["revenue"]),
        "cfo_to_consolidated_profit": ratio(cash.get("n_cashflow_act"), a.get("n_income")),
        "liabilities_to_assets": ratio(assets.get("total_liab"), assets.get("total_assets")),
        "current_ratio": ratio(assets.get("total_cur_assets"), assets.get("total_cur_liab")),
        "operating_cash_less_capex": diff(cash.get("n_cashflow_act"), cash.get("c_pay_acq_const_fiolta")),
    }
    out["annual_parent_profit"] = [
        {"year": d[:4], "amount": inc[d]["n_income_attr_p"]}
        for d in sorted(inc, reverse=True)
        if d.endswith("1231") and num(inc[d]["n_income_attr_p"])
    ][:5]
    out["basis"] = "YTD consolidated statements; YoY suppressed for nonpositive bases; ratios are fractions"
    return out


def rank(value, values):
    v = [x for x in values if num(x) and x > 0]
    result = {
        "n": len(v),
        "median": median(v) if len(v) >= 3 else None,
        "rank_pct": None,
        "relative_pct": None,
    }
    if result["median"] and num(value) and value > 0:
        result["rank_pct"] = 100 * (sum(x < value for x in v) + 0.5 * sum(x == value for x in v)) / len(v)
        result["relative_pct"] = growth(value, result["median"])
    return result


def peer_group(db, r, val):
    date = val["trade_date"]
    code = r["symbol"]
    t, stamp = surface(db, "bak_basic")
    v, vs = surface(db, "daily_basic")
    db.create_function("available_cst", 1, _stamp, deterministic=True)
    membership = db.execute(
        f"SELECT ts_code,industry,available_cst({stamp}) FROM {t} WHERE trade_date=? AND available_cst({stamp})<=?",
        (date, r["as_of"]),
    ).fetchall()
    industries = defaultdict(set)
    times = {}
    for c, sector, known in membership:
        if sector and sector.strip():
            industries[c].add(sector.strip())
            times[c] = max(known, times.get(c, ""))
    if len(industries[code]) != 1:
        return None
    sector = next(iter(industries[code]))
    members = {c for c, x in industries.items() if c != code and x == {sector}}
    prices = db.execute(
        f"SELECT ts_code,pe_ttm,pb,available_cst({vs}) FROM {v} WHERE trade_date=? and available_cst({vs})<=?",
        (date, r["as_of"]),
    ).fetchall()
    multiples = defaultdict(set)
    latest = times[code]
    for c, pe, pb, known in prices:
        if c in members:
            multiples[c].add((pe, pb))
            latest = max(latest, known, times[c])
    obs = [next(iter(s)) for s in multiples.values() if len(s) == 1]
    return dict(
        source=t + "+" + v,
        known_at=latest,
        industry=sector,
        trade_date=date,
        universe_ex_target=len(members),
        unique_prices=len(obs),
        pe_ttm=rank(val["pe_ttm"], [x[0] for x in obs]),
        pb=rank(val["pb"], [x[1] for x in obs]),
        basis="Tushare bak_basic, same date, ex target, positive multiples, tie midpoint, minimum 3",
    )


def disclosures(db, r, inc, start=None):
    end = r["trade_date"]
    begin = start or (dt.datetime.strptime(end, "%Y%m%d") - dt.timedelta(days=365)).strftime("%Y%m%d")
    items = []
    missing = []
    for t, row in inc.items():
        if begin <= row["released"] <= end:
            items.append(
                dict(
                    kind="定期报告",
                    ann_date=row["released"],
                    end_date=t,
                    source=row["source"],
                    known_at=row["known_at"],
                )
            )
    for name, fields in ANN_FIELDS.items():
        try:
            records = rows(
                db,
                r,
                name,
                "ann_date,end_date," + fields,
                "ts_code=? and ann_date between ? and ?",
                (r["symbol"], begin, end),
                "ann_date desc,known_at desc",
            )
        except sqlite3.Error:
            missing.append(name)
            continue
        for x in records:
            if not valid_date(x["ann_date"]) or not valid_date(x["end_date"]):
                continue
            if (
                name == "dividend"
                and x["imp_ann_date"]
                and (not valid_date(x["imp_ann_date"]) or x["imp_ann_date"] > end)
            ):
                continue
            x["kind"] = {"forecast": "业绩预告", "express": "业绩快报", "dividend": "分红进度"}[name]
            items.append(x)
    uniq = {}
    for x in sorted(items, key=lambda x: (x["ann_date"], x["known_at"]), reverse=True):
        key = (x["kind"], x["end_date"], x["ann_date"], x.get("div_proc"))
        uniq.setdefault(key, x)
    return {
        "from": begin,
        "through": end,
        "scope": "结构化披露：定期报告、业绩预告、快报、分红进度；非全部交易所公告。公告日不等于事件日。",
        "missing_sources": missing,
        "items": list(uniq.values())[:30],
        "eligible_count": len(uniq),
    }


def stock(db, r, save, data, limits, *, full_text=False):
    sym = r["symbol"]
    prices = _ts(db, r, "daily", "close", sym, 2)
    price = prices[0] if prices else None
    if len(prices) > 1 and prices[0]["trade_date"] == prices[1]["trade_date"]:
        limits.append("AMBIGUOUS_STOCK_PRICE")
        price = None
    save("price", price)
    # Align *every* financial vintage to the valuation day, not only the most recent quarter.
    statement_request = dict(r, trade_date=price["trade_date"]) if price else r
    histories = {}
    revisions = []
    cut = r["trade_date"]
    for k in FIELDS:
        try:
            h, bad = financial_rows(db, statement_request, k, revisions=revisions)
        except sqlite3.Error:
            h, bad = {}, set()
            limits.append("STATEMENT_SOURCE_UNAVAILABLE:" + k)
        if bad:
            limits.append("AMBIGUOUS_STATEMENT:" + k)
        if bad and max(bad) >= max(h, default=""):
            h = {}
        histories[k] = h
        save(k, h.get(max(h, default="")))
    if histories["income"]:
        data["financials"] = financials(histories, limits)
        from .equity_review import metrics

        save("equity_review", metrics(db, statement_request, histories, data["financials"]))
        refs = []
        for k, h in histories.items():
            for period, v in h.items():
                refs.append([k, period, v["released"], v["known_at"], v["update_flag"]])
        save(
            "statement_versions",
            dict(
                source="consolidated_statements",
                known_at=max(x[3] for x in refs),
                fields=["table", "end", "disclosure", "known_at", "update_flag"],
                rows=refs,
            ),
        )
        periods = []
        for end in sorted(histories["income"], reverse=True)[:8]:
            h = {name: {t: v for t, v in table.items() if t <= end} for name, table in histories.items()}
            gaps = []
            metrics = financials(h, gaps)
            periods.append(
                dict(
                    end=end,
                    quarter=metrics["quarter"],
                    ttm=metrics["ttm"],
                    quality=metrics["quality"],
                    gaps=gaps,
                )
            )
        save(
            "statement_trend",
            dict(
                source="consolidated_statements",
                known_at=max(
                    [x[3] for x in refs] + [v["known_at"] for x in revisions for v in x["versions"]]
                ),
                periods=periods,
                revisions=revisions,
                valuation_day=statement_request["trade_date"],
                basis="versions visible at one valuation cutoff, not a backtest of original reports",
            ),
        )
    ann = disclosures(db, r, histories["income"])
    from .filings import visible

    docs = visible(r, ann["from"], full_text)
    if docs["items"]:
        save(
            "filings",
            dict(docs, source="local_pdf_archive", known_at=max(x["known_at"] for x in docs["items"])),
        )
    else:
        data["filings"] = docs
    if docs["status"] != "AVAILABLE" and (full_text or docs["invalid"] or "公告" in r.get("question", "")):
        limits.append("FILINGS_" + docs["status"])
    data["announcements"] = ann
    if ann["missing_sources"] or not ann["items"]:
        limits.append("PARTIAL_DISCLOSURES")
    if ann["items"]:
        save(
            "disclosure_source",
            dict(source="structured_filings", known_at=max(e["known_at"] for e in ann["items"])),
        )
    try:
        tbl, _ = surface(db, "daily_basic")
        has_mv = "total_mv" in {o[1] for o in db.execute("pragma table_info(" + tbl + ")")}
        cols = "ts_code,trade_date,close,pe_ttm,pb" + (",total_mv" if has_mv else "")
        history = rows(
            db,
            r,
            "daily_basic",
            cols,
            "ts_code=? and trade_date<=?",
            (sym, cut),
            "trade_date desc,known_at desc",
            253,
        )
    except sqlite3.Error:
        history = []
    val = history[0] if history else None
    if (
        not val
        or not price
        or price["trade_date"] != val["trade_date"]
        or not num(price["close"])
        or not num(val["close"])
        or not math.isclose(price["close"], val["close"], abs_tol=1e-6)
    ):
        limits.append("VALUATION_PRICE_MISMATCH")
        return
    if sum(v["trade_date"] == val["trade_date"] for v in history) != 1:
        limits.append("AMBIGUOUS_VALUATION")
        return
    save("valuation", val)
    vdate = val["trade_date"]
    prev = history[1:]
    if len({x["trade_date"] for x in prev}) != len(prev):
        limits.append("AMBIGUOUS_VALUATION_HISTORY")
        prev = []
    past = {k: rank(val[k], [x[k] for x in prev]) for k in ("pe_ttm", "pb")}
    if len(prev) < 3:
        limits.append("INSUFFICIENT_HISTORY")
    save(
        "valuation_history",
        dict(
            source=val["source"],
            known_at=max(v["known_at"] for v in history),
            through=vdate,
            first=history[-1]["trade_date"],
            observations=len(prev),
            **past,
        ),
    )
    if num(val.get("total_mv")) and val["total_mv"] > 0:
        value = val["total_mv"] * 10000
        val["market_cap_cny"] = value
        fin = data.get("financials")
        if fin and all(row[2] <= vdate for row in data["statement_versions"]["rows"]):
            val["pe_from_statements"] = ratio(value, fin["ttm"]["parent_profit"])
        elif fin:
            limits.append("EARNINGS_AFTER_VALUATION")
    try:
        group = peer_group(db, r, val)
    except sqlite3.Error:
        group = None
    save("peers", group)
    if group and min(group[k]["n"] for k in ("pe_ttm", "pb")) < 3:
        limits.append("THIN_PEER_GROUP")


def fund(db, r, save, data, limits):
    s = r["symbol"]
    d = r["trade_date"]
    cut = r["as_of"][:10].replace("-", "")
    try:
        basic = rows(
            db,
            r,
            "fund_basic",
            "ts_code,name,benchmark,management,m_fee,c_fee,invest_type,list_date",
            "ts_code=? AND list_date<=?",
            (s, d),
            "known_at desc",
            1,
        )
        if basic:
            save("fund_profile", basic[0])
    except sqlite3.Error:
        pass
    prices = _ts(db, r, "fund_daily", "close", s, 61)
    save("price", prices[0] if prices else None)
    try:
        navs = rows(
            db,
            r,
            "fund_nav",
            "ts_code,nav_date,ann_date,unit_nav,update_flag",
            "ts_code=? AND nav_date<=? AND ann_date<=?",
            (s, d, cut),
            "nav_date desc,ann_date desc,update_flag desc,known_at desc",
            200,
        )
    except sqlite3.Error:
        navs = []
    days = {}
    bad = set()
    quotes = {}
    for x in navs:
        n = x["nav_date"]
        a = x["ann_date"]
        if not valid_date(n) or not valid_date(a) or a < n:
            continue
        old = days.setdefault(n, x)
        if (
            all(x[k] == old[k] for k in ("ann_date", "update_flag", "known_at"))
            and old["unit_nav"] != x["unit_nav"]
        ):
            bad.add(n)
    for x in prices:
        t = x["trade_date"]
        if t in quotes:
            bad.add(t)
        quotes[t] = x
    ok = {n: v for n, v in days.items() if n not in bad and num(v["unit_nav"]) and v["unit_nav"] > 0}
    save("nav", ok.get(max(ok, default="")))
    if d in bad:
        limits.append("AMBIGUOUS_PRICE_OR_NAV")
    if d in days and d not in ok:
        limits.append("INVALID_NAV_VERSION")
    matched = []
    for t in sorted(quotes.keys() & ok.keys(), reverse=True):
        q = quotes[t]
        n = ok[t]
        v = growth(q["close"], n["unit_nav"])
        if v is None or q["close"] <= 0:
            continue
        matched.append(
            dict(
                date=t,
                close=q["close"],
                unit_nav=n["unit_nav"],
                premium_pct=v,
                ann_date=n["ann_date"],
                known_at=max(n["known_at"], q["known_at"]),
            )
        )
    if matched:
        latest = matched[0]
        previous = [x for x in matched if x["date"] < d][:20]
        vals = [x["premium_pct"] for x in previous]
        save(
            "premium_reference",
            dict(
                source=prices[0]["source"] + "+" + ok[latest["date"]]["source"],
                known_at=max(x["known_at"] for x in matched),
                last_matched=latest,
                prior_pairs=len(vals),
                prior_median_pct=median(vals) if len(vals) >= 3 else None,
                prior_first=previous[-1]["date"] if previous else None,
                basis="close / unit NAV, matched dates, not intraday IOPV",
            ),
        )
        if latest["date"] == d:
            return latest["premium_pct"]
    return None
