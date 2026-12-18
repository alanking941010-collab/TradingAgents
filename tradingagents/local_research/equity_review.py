"""Point-in-time equity analytics for the public panel. No raw text goes into a card."""

import math
import sqlite3

from .securities import diff, growth, num, quarterly, ratio, rows, valid_date


def _deducted(db, request, end):
    # Optional indicator. Never substitute unadjusted parent profit for a missing period.
    if request["symbol"].endswith(".BJ"):
        return None, []  # no independent identifier mapping in this adapter
    try:
        history = rows(
            db,
            request,
            "fina_indicator",
            "ts_code,end_date,ann_date,update_flag,profit_dedt",
            "ts_code=? AND end_date BETWEEN ? AND ? AND ann_date>=end_date AND ann_date<=?",
            (request["symbol"], end[:4] + "0331", end, request["trade_date"]),
            "end_date desc,ann_date desc,update_flag desc,known_at desc",
            1001,
        )
    except sqlite3.Error:
        return None, []
    if len(history) > 1000:
        return None, []
    chosen = {}
    for row in history:
        if not valid_date(row["ann_date"]) or not valid_date(row["end_date"]):
            continue
        prior = chosen.setdefault(row["end_date"], row)
        if (
            all(row[k] == prior[k] for k in ("ann_date", "update_flag", "known_at"))
            and prior["profit_dedt"] != row["profit_dedt"]
        ):
            return None, []
    value = quarterly(chosen, end, "profit_dedt")
    return value, list(chosen.values()) if num(value) else []


def _pct(a, b):
    value = ratio(a, b)
    return 100 * value if value is not None else None


def metrics(db, request, hist, fin):
    """Use the *same* selected consolidated revisions and SQL snapshot as financials()."""
    inc = hist["income"]
    cash = hist["cashflow"]
    end = fin["period"]
    quarter = fin["quarter"]
    prior = fin["prior"]
    prev = (
        end[:4] + {"1231": "0930", "0930": "0630", "0630": "0331"}.get(end[4:], "")
        if not end.endswith("0331")
        else prior[:4] + "1231"
    )

    def period_values(t):
        rev = quarterly(inc, t, "revenue")
        cost = quarterly(inc, t, "oper_cost")
        profit = quarterly(inc, t, "n_income_attr_p")
        return dict(
            revenue_cny=rev,
            parent_profit_cny=profit,
            gross_margin_pct=_pct(diff(rev, cost), rev),
            parent_net_margin_pct=_pct(profit, rev),
        )

    q = period_values(end)
    previous = period_values(prev)
    old = period_values(prior)
    ded, extra = _deducted(db, request, end)
    q.update(
        deducted_parent_profit_cny=ded,
        revenue_yoy_pct=quarter["revenue"]["yoy_pct"],
        parent_profit_yoy_pct=quarter["parent_profit"]["yoy_pct"],
        gross_margin_qoq_pp=diff(q["gross_margin_pct"], previous["gross_margin_pct"]),
        parent_profit_qoq_pct=growth(q["parent_profit_cny"], previous["parent_profit_cny"]),
    )
    bridge = {}
    rev = q["revenue_cny"]
    base = old["revenue_cny"]
    change = diff(q["parent_profit_cny"], old["parent_profit_cny"])
    if all(num(v) for v in (rev, base, change)) and rev > 0 and base > 0:
        volume = (rev - base) * old["parent_net_margin_pct"] / 100
        margin = rev * (q["parent_net_margin_pct"] - old["parent_net_margin_pct"]) / 100
        if math.isclose(volume + margin, change, abs_tol=1e-5):
            bridge = dict(
                profit_change_cny=change,
                revenue_effect_cny=volume,
                margin_effect_cny=margin,
                margin_share_pct=_pct(margin, change),
            )
    # Same period end for every component, including the previous fiscal year and prior YTD.
    periods = [end] if end.endswith("1231") else [end, prior[:4] + "1231", prior]
    cf_values = {}
    if max(cash, default="") == end and all(t in inc and t in cash for t in periods):

        def rolling(table, column):
            values = [table[t].get(column) for t in periods]
            if all(num(x) for x in values):
                return values[0] if len(values) == 1 else math.fsum([values[0], values[1], -values[2]])

        cfo = rolling(cash, "n_cashflow_act")
        profit = rolling(inc, "n_income")
        coverage = _pct(cfo, profit)
        if num(coverage):
            cf_values = dict(operating_cash_cny=cfo, consolidated_profit_cny=profit, coverage_pct=coverage)
    inputs = [v for table in (inc, cash) for v in table.values()] + extra
    return dict(
        source="consolidated_statements" + ("+" + extra[0]["source"] if extra else ""),
        known_at=max(v["known_at"] for v in inputs),
        end=end,
        previous_end=prev,
        quarterly=q,
        previous_quarter=previous,
        profit_bridge=bridge,
        cash_coverage=cf_values,
    )


def sensitivity(cards):
    """A fixed stress grid, not a model forecast or a support citation."""
    by_field = {c["field"]: c for c in cards.values()}
    val = by_field.get("valuation")
    fin = by_field.get("financials")
    if not val or not fin or val["scope"] != fin["scope"]:
        return {}
    cap = val["values"].get("market_cap_cny")
    earned = fin["values"].get("ytd.parent_profit.amount")
    if not num(cap) or cap <= 0:
        return {}
    out = {}
    for pe in (15, 18, 20):
        out[f"annual_profit_cny_at_pe_{pe}"] = cap / pe
        out[f"profit_cny_for_10pct_at_pe_{pe}"] = cap * 1.10 / pe
        if num(earned) and fin["period"].endswith("0930") and fin["period"][:4] == val["period"][:4]:
            out[f"q4_required_cny_at_pe_{pe}"] = cap / pe - earned
    return out
