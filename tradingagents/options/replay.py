"""Historical replay and post-trade review for structured SHFE option strategies."""

from __future__ import annotations

from datetime import datetime
from statistics import median
from typing import Any, Iterable

from tradingagents.local_research.request import active_request, admitted_symbol, clock, route, using_request
from tradingagents.options.data_loader import format_iso
from tradingagents.options.strategies import build_option_strategy_candidate

from .hedge import replay_daily


def _round(value: float | None, digits: int = 8) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _cash(value: float | None, contract_multiplier: int, digits: int = 4) -> float | None:
    if value is None:
        return None
    return _round(float(value) * contract_multiplier, digits)


def _parse_date(value: str) -> datetime:
    s = str(value)
    if len(s) == 8 and s.isdigit():
        return datetime.strptime(s, "%Y%m%d")
    return datetime.strptime(s[:10], "%Y-%m-%d")


def _as_review_dates(entry_date: str, review_dates: Iterable[str] | None) -> tuple[list[str], list[str]]:
    raw_dates = [entry_date] if review_dates is None else [str(item) for item in review_dates]
    if not raw_dates:
        raw_dates = [entry_date]
    input_dates = [format_iso(item) or str(item) for item in raw_dates]
    entry_dt = _parse_date(entry_date)
    for item in input_dates:
        if _parse_date(item) < entry_dt:
            raise ValueError(f"review_date {item!r} is before entry_date {format_iso(entry_date)!r}")
    resolved_dates = sorted(input_dates, key=_parse_date)
    return input_dates, resolved_dates


def _iv_regime(atm_iv: float | None) -> str:
    if atm_iv is None:
        return "unknown"
    if atm_iv < 0.20:
        return "low_iv"
    if atm_iv < 0.35:
        return "moderate_iv"
    return "high_iv"


def _post_trade_review(final_mark: dict[str, Any]) -> dict[str, Any]:
    pnl_cash = float(final_mark.get("pnl_cash") or 0.0)
    if pnl_cash > 0:
        outcome = "profitable"
        diagnosis = "Favorable post-trade replay: marked PnL is positive versus the entry structure."
    elif pnl_cash < 0:
        outcome = "loss_making"
        diagnosis = "Adverse post-trade replay: marked PnL is negative versus the entry structure."
    else:
        outcome = "flat"
        diagnosis = "Flat post-trade replay: marked PnL is unchanged versus the entry structure."
    return {
        "outcome": outcome,
        "diagnosis": diagnosis,
        "final_trade_date": final_mark["trade_date"],
        "final_pnl_cash": final_mark.get("pnl_cash"),
    }


def _summary(marks: list[dict[str, Any]]) -> dict[str, Any]:
    final = marks[-1]
    best = max(marks, key=lambda row: float(row.get("pnl_cash") or 0.0))
    worst = min(marks, key=lambda row: float(row.get("pnl_cash") or 0.0))
    return {
        "review_count": len(marks),
        "final_trade_date": final["trade_date"],
        "final_pnl": final.get("pnl"),
        "final_pnl_cash": final.get("pnl_cash"),
        "best_trade_date": best["trade_date"],
        "best_pnl_cash": best.get("pnl_cash"),
        "worst_trade_date": worst["trade_date"],
        "worst_pnl_cash": worst.get("pnl_cash"),
        "post_trade_review": _post_trade_review(final),
    }


def _performance_summary(marks: list[dict[str, Any]]) -> dict[str, Any]:
    pnl_values = [float(mark.get("pnl_cash") or 0.0) for mark in marks]
    positive = [value for value in pnl_values if value > 0]
    negative = [value for value in pnl_values if value < 0]
    flat = [value for value in pnl_values if value == 0]
    running_peak = 0.0
    max_drawdown = 0.0
    pnl_path: list[dict[str, Any]] = []
    regime_buckets: dict[str, dict[str, Any]] = {}

    for mark, pnl_cash in zip(marks, pnl_values):
        running_peak = max(running_peak, pnl_cash)
        max_drawdown = max(max_drawdown, running_peak - pnl_cash)
        iv_context = mark.get("iv_context") or {}
        regime = iv_context.get("iv_regime") or "unknown"
        row = {
            "trade_date": mark.get("trade_date"),
            "underlying_price": mark.get("underlying_price"),
            "pnl_cash": mark.get("pnl_cash"),
            "pnl_pct_of_margin": mark.get("pnl_pct_of_margin"),
            "atm_iv": iv_context.get("atm_iv"),
            "iv_regime": regime,
            "term_shape": iv_context.get("term_shape"),
        }
        pnl_path.append(row)
        bucket = regime_buckets.setdefault(
            regime,
            {"count": 0, "average_pnl_cash": 0.0, "best_pnl_cash": None, "worst_pnl_cash": None},
        )
        bucket["count"] += 1
        bucket["average_pnl_cash"] += pnl_cash
        bucket["best_pnl_cash"] = (
            pnl_cash if bucket["best_pnl_cash"] is None else max(float(bucket["best_pnl_cash"]), pnl_cash)
        )
        bucket["worst_pnl_cash"] = (
            pnl_cash if bucket["worst_pnl_cash"] is None else min(float(bucket["worst_pnl_cash"]), pnl_cash)
        )

    for bucket in regime_buckets.values():
        if bucket["count"]:
            bucket["average_pnl_cash"] = _round(float(bucket["average_pnl_cash"]) / int(bucket["count"]), 4)
        bucket["best_pnl_cash"] = _round(bucket["best_pnl_cash"], 4)
        bucket["worst_pnl_cash"] = _round(bucket["worst_pnl_cash"], 4)

    count = len(pnl_values)
    return {
        "summary_type": "option_replay_performance_distribution",
        "review_count": count,
        "winning_mark_count": len(positive),
        "losing_mark_count": len(negative),
        "flat_mark_count": len(flat),
        "win_rate": None,
        "profitable_mark_fraction": _round(len(positive) / count, 8) if count else None,
        "average_pnl_cash": _round(sum(pnl_values) / count, 4) if count else None,
        "median_pnl_cash": _round(median(pnl_values), 4) if count else None,
        "final_pnl_cash": _round(pnl_values[-1], 4) if pnl_values else None,
        "max_drawdown_cash": _round(max_drawdown, 4),
        "pnl_path": pnl_path,
        "iv_regime_breakdown": regime_buckets,
        "notes": [
            "Marks along one delta-hedged trade; not an independent-trade win rate.",
            "IV regime buckets are diagnostics from close-based implied volatility snapshots, not executable volatility quotes.",
        ],
    }


def build_option_strategy_replay(
    symbol: str,
    strategy_type: str,
    entry_date: str,
    review_dates: Iterable[str] | None = None,
    expiry: str | None = None,
    risk_budget_cash: float | None = None,
    *,
    lots=1,
    costs=None,
    policy="auto",
    as_of=None,
    decision_time="15:00:00",
) -> dict[str, Any]:
    """Freeze the entry legs. Default to per-day visibility; explicit as_of is a retrospective audit."""
    original, dates = _as_review_dates(entry_date, review_dates)
    if len(set(dates)) != len(dates):
        raise ValueError("duplicate review date")
    scope = active_request()
    if scope and (
        not admitted_symbol(symbol)
        or "options" not in scope["modules"]
        or dates[-1].replace("-", "") > scope["trade_date"]
    ):
        raise ValueError("outside scoped replay")
    if scope and as_of and clock(as_of) > clock(scope["as_of"]):
        raise ValueError("replay exceeds cutoff")
    symbol = (scope or {}).get("contract") or symbol
    cut = clock(as_of or (format_iso(entry_date) + "T" + decision_time + "+08:00")).isoformat()
    if scope:
        cut = min(cut, scope["as_of"])
    with using_request(route("", cut, trade_date=entry_date, symbol=symbol, intent="options")):
        entry = build_option_strategy_candidate(
            symbol,
            strategy_type=strategy_type,
            trade_date=entry_date,
            expiry=expiry,
            risk_budget_cash=risk_budget_cash,
        )
    ledger = replay_daily(
        entry, dates, lots=lots, costs=costs, policy=policy, as_of=as_of, decision_time=decision_time
    )
    mult = ledger["multiplier"]
    margin = entry.get("margin", {}).get("margin_required_cash")
    margin = margin * lots if margin else None
    marks = []
    initial = None
    leg_total = 0.0
    for day in ledger["days"]:
        value = sum(x["lots"] * x["price"] for x in day["legs"])
        if initial is None:
            initial = value
        net = day["cumulative_net"]
        leg_total += day["options_pnl"]
        data = [dict(x, mark_price=x["price"]) for x in day["legs"]]
        iv = sum(row["iv"] for row in data) / len(data)
        marks.append(
            dict(
                trade_date=day["date"],
                underlying_symbol=entry["underlying_symbol"],
                underlying_price=day["forward"],
                mark_value=value,
                mark_value_cash=value * mult,
                entry_value=initial,
                entry_value_cash=initial * mult,
                pnl=net / mult,
                pnl_cash=net,
                pnl_pct_of_margin=net / margin if margin else None,
                option_only_pnl_cash=leg_total,
                leg_marks=data,
                iv_context=dict(atm_iv=None, leg_mean_iv=iv, iv_regime=_iv_regime(iv)),
                basis=day["basis"],
            )
        )
    selected = [x for x in marks if x["trade_date"] in dates]
    summary = _summary(selected)
    summary.update(
        net_after_costs=True,
        closed=ledger["closed"],
        mode=ledger["mode"],
        gross_cny=ledger["gross_cny"],
        cost_cny=ledger["cost_cny"],
    )
    basis_used = sorted({d["basis"] for d in ledger["days"]})
    return dict(
        strategy_type=entry["strategy_type"],
        product=entry["product"],
        entry=dict(
            trade_date=entry["trade_date"],
            underlying_symbol=entry["underlying_symbol"],
            underlying_price=ledger["days"][0]["forward"],
            expiry=entry["expiry"],
            net_premium=initial,
            net_premium_cash=initial * mult,
            margin_required_cash=margin,
            risk_budget=entry.get("risk_budget"),
            legs=entry["legs"],
            execution_legs=ledger["days"][0]["legs"],
        ),
        input_review_dates=original,
        resolved_review_dates=dates,
        marks=selected,
        summary=summary,
        performance_summary=_performance_summary(marks),
        hedged_ledger=ledger,
        assumptions=dict(
            replay_price_basis="option close + futures close"
            if basis_used == ["close"]
            else "+".join(basis_used),
            entry_selection="fixed legs selected on entry date, closing-mark simulation",
            same_legs_marked_by_ts_code=True,
            post_trade_review=True,
            performance_distribution_included=True,
            review_date_ordering="chronological",
            input_review_dates=original,
            resolved_review_dates=dates,
            iv_regime_grouping="leg_mean_iv",
            fees_and_slippage_after_entry_modeled=True,
            hedge="nearest whole futures lot at entry and each close, flat at exit",
            date_order_days=[(_parse_date(d) - _parse_date(entry_date)).days for d in dates],
        ),
    )
