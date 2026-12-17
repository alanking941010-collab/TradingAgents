"""Daily, integer-lot, self-financing futures hedge for a fixed SHFE option structure.

One execution ledger. Never infer that retrospective closing marks were tradable.
"""

from __future__ import annotations

import math
from contextlib import closing
from dataclasses import asdict, dataclass
from math import exp, fsum, isfinite, sqrt

from tradingagents.local_research.request import active_request, clock, route, using_request

from .contract_specs import contract_multiplier_for_product
from .data_loader import connect_shfe_ro, format_iso, load_option_chain_snapshot
from .greeks import black76_greeks
from .pricing import _d1_d2, implied_volatility
from .sessions import sessions, ymd


@dataclass(frozen=True)
class Costs:
    """One-side charges. Slippage in ticks, fees in CNY per lot."""

    option_tick: float
    futures_tick: float
    option_fee: float = 5.0
    futures_fee: float = 3.0
    option_ticks: float = 2.0
    option_fraction: float = 0.005
    futures_ticks: float = 1.0
    scale: float = 1.0

    def __post_init__(self):
        if (
            not all(isfinite(x) and x >= 0 for x in asdict(self).values())
            or min(self.option_tick, self.futures_tick) <= 0
        ):
            raise ValueError("invalid cost assumptions")

    def charge(self, legs, change, mult):
        fees = abs(change) * self.futures_fee
        slip = abs(change) * self.futures_tick * self.futures_ticks * mult
        for leg in legs:
            qty = abs(leg["lots"])
            fees += qty * self.option_fee
            slip += (
                qty * mult * max(self.option_ticks * self.option_tick, self.option_fraction * leg["price"])
            )
        return self.scale * fees, self.scale * slip


def default_costs(product):
    # Match trading-desk-v1/backtest.py costs_for, only for products calibrated there.
    ticks = {"CU": (2, 10), "AL": (1, 5), "ZN": (1, 5)}
    if product not in ticks:
        raise ValueError("provide explicit Costs for this metal")
    return Costs(*ticks[product])


def _valid(x):
    return x is not None and isfinite(x) and x > 0


def marks_for_day(snapshot, legs, rate, policy="auto"):
    """Use one coherent basis for every leg and the same-month hedge."""
    quotes = {x.ts_code: x for x in snapshot.options}
    if len(quotes) != len(snapshot.options):
        raise ValueError("duplicate option code")
    if not legs or any(leg["ts_code"] not in quotes for leg in legs):
        raise ValueError("missing fixed leg")
    chosen = [quotes[leg["ts_code"]] for leg in legs]
    if len({(q.underlying_symbol, q.maturity_date, q.term_sessions) for q in chosen}) != 1:
        raise ValueError("mixed delivery or tenor")
    q0 = chosen[0]
    n = q0.term_sessions
    if n is None or n <= 0:
        raise ValueError("exit before exercise; expiry settlement not modeled")
    if q0.underlying_symbol + ".SHF" != snapshot.underlying_symbol:
        raise ValueError("contract mismatch")
    t = n / 252
    day = snapshot.trade_date

    # A capture timestamp is not a closing quote time. Reject a book unless both sides
    # of each parity pair carry the same verified closing timestamp.
    def parity():
        pairs = {}
        for q in quotes.values():
            if (q.underlying_symbol, q.maturity_date) != (q0.underlying_symbol, q0.maturity_date):
                continue
            if (
                not q.book_at
                or not (day + "T14:59:00+08:00" <= q.book_at <= day + "T15:00:00+08:00")
                or not _valid(q.bid_ask_mid)
            ):
                continue
            sides = pairs.setdefault((q.strike, q.book_at), {})
            if q.call_put in sides:
                return None
            sides[q.call_put] = q.bid_ask_mid
        if len({q.book_at for q in chosen}) != 1:
            return None
        forwards = []
        for q in chosen:
            pair = pairs.get((q.strike, q.book_at), {})
            if not {"P", "C"} <= pair.keys():
                return None
            forwards.append(q.strike + exp(rate * t) * (pair["C"] - pair["P"]))
        if not all(_valid(x) for x in forwards) or max(forwards) / min(forwards) > 1.002:
            return None
        return fsum(forwards) / len(forwards)

    if policy not in ("auto", "close", "settle", "mid"):
        raise ValueError("unknown basis")
    for basis in ("mid", "close", "settle") if policy == "auto" else (policy,):
        F = parity() if basis == "mid" else getattr(q0, "futures_" + basis)
        if not _valid(F):
            continue
        result = []
        for leg, q in zip(legs, chosen):
            price = q.bid_ask_mid if basis == "mid" else getattr(q, basis)
            if not _valid(price):
                break
            iv = implied_volatility(price, F, q.strike, t, rate, q.call_put)
            if not iv or iv <= 1e-6:
                break
            g = black76_greeks(F, q.strike, t, rate, iv, q.call_put)
            d1, d2 = _d1_d2(F, q.strike, t, iv)
            result.append(
                dict(
                    ts_code=q.ts_code,
                    price=price,
                    iv=iv,
                    lots=leg["lots"],
                    volume=q.volume,
                    **asdict(g),
                    vanna=-g.vega * d2 / (F * iv * sqrt(t)),
                    volga=g.vega * d1 * d2 / iv,
                )
            )
        if len(result) == len(legs):
            return F, basis, n, result
    raise ValueError("no consistent positive mark and invertible IV for " + day)


def replay_daily(entry, dates, *, lots=1, costs=None, policy="auto", as_of=None, decision_time="15:00:00"):
    from datetime import time

    if type(lots) is not int or lots <= 0:
        raise ValueError("positive integer lots required")
    stamp = time.fromisoformat(decision_time)
    decision_time = stamp.isoformat(timespec="seconds")
    if stamp.tzinfo or stamp < time(15):
        raise ValueError("invalid CST closing decision time")
    rate = entry["risk_free_rate"]
    product = entry["product"]
    underlying = entry["underlying_symbol"]
    mult = contract_multiplier_for_product(product)
    if entry["contract_multiplier"] != mult:
        raise ValueError("multiplier mismatch")
    legs = []
    for item in entry["legs"]:
        qty = item["quantity"]
        if item["side"] not in ("BUY", "SELL") or int(qty) != qty or qty <= 0:
            raise ValueError("invalid lots")
        legs.append(
            dict(ts_code=item["ts_code"], lots=lots * int(qty) * (1 if item["side"] == "BUY" else -1))
        )
    costs = costs or default_costs(product)
    start = ymd(entry["trade_date"])
    end = ymd(dates[-1])
    scope = active_request()
    if scope and (
        end > scope["trade_date"]
        or "options" not in scope["modules"]
        or scope["product"] != product
        or (scope.get("contract") and underlying != scope["contract"])
    ):
        raise ValueError("replay outside request")
    ceiling = clock(as_of).isoformat() if as_of else None
    if ceiling and ceiling[:10].replace("-", "") < end:
        raise ValueError("invalid review date")
    if scope and ceiling and ceiling > scope["as_of"]:
        raise ValueError("replay exceeds scope")
    with closing(connect_shfe_ro()) as db:
        timeline = [start] + sessions(
            db, start, end, ceiling or format_iso(end) + "T" + decision_time + "+08:00"
        )
    if not {ymd(d) for d in dates}.issubset(timeline):
        raise ValueError("review not a trading session")
    records: list[dict] = []
    prev: dict | None = None
    hedge = 0
    total = 0.0
    totals = {
        k: 0.0 for k in ("delta", "gamma", "theta", "vega", "vanna", "volga", "residual", "fees", "slippage")
    }
    for i, d in enumerate(timeline):
        iso = format_iso(d)
        cutoff = ceiling or iso + "T" + decision_time + "+08:00"
        if scope:
            cutoff = min(cutoff, scope["as_of"])
        req = route("", cutoff, trade_date=d, symbol=underlying, intent="options")
        with using_request(req):
            snap = load_option_chain_snapshot(underlying, d, expiry=entry["expiry"])
        forward, basis, n, rows = marks_for_day(snap, legs, rate, policy)
        if any(q["volume"] <= 0 for q in rows) and i in (0, len(timeline) - 1):
            raise ValueError("untraded entry or exit leg")
        delta = fsum(x["lots"] * x["delta"] for x in rows)
        last = bool(i and i == len(timeline) - 1)
        target = 0 if last else -round(delta)
        trade = target - hedge
        fees, slip = costs.charge(rows if not i or last else [], trade, mult)
        att = {k: 0.0 for k in totals}
        pnl_opt = pnl_hedge = 0.0
        if prev:
            if prev["sessions"] - n != 1:
                raise ValueError("calendar mismatch")
            move = forward - prev["forward"]
            pnl_hedge = hedge * move * mult
            att["delta"] = pnl_hedge
            for a, b in zip(prev["legs"], rows):
                m = a["lots"] * mult
                ds = b["iv"] - a["iv"]
                pnl_opt += m * (b["price"] - a["price"])
                att["delta"] += m * a["delta"] * move
                att["gamma"] += m * 0.5 * a["gamma"] * move**2
                att["theta"] += m * a["theta"] / 252
                att["vega"] += m * a["vega"] * ds
                att["vanna"] += m * a["vanna"] * move * ds
                att["volga"] += m * 0.5 * a["volga"] * ds**2
        att["residual"] = pnl_opt + pnl_hedge - fsum(att.values())
        att["fees"] = -fees
        att["slippage"] = -slip
        pnl = pnl_opt + pnl_hedge - fees - slip
        total += pnl
        for key, v in att.items():
            totals[key] += v
        mark = dict(
            date=iso,
            as_of=cutoff,
            known_at=snap.known_at,
            forward=forward,
            sessions=n,
            basis=basis,
            legs=rows,
            pre_hedge_lots=hedge,
            trade_lots=trade,
            hedge_lots=target,
            option_delta_lots=delta,
            residual_delta_lots=0 if last else delta + target,
            closed=last,
            options_pnl=pnl_opt,
            futures_pnl=pnl_hedge,
            fees=fees,
            slippage=slip,
            pnl=pnl,
            cumulative_net=total,
            attribution=att,
        )
        if not math.isclose(pnl, fsum(att.values()), abs_tol=1e-7):
            raise ValueError("P&L reconciliation failed")
        records.append(mark)
        prev = mark
        hedge = target
    entry_vega = fsum(x["lots"] * x["vega"] for x in records[0]["legs"]) * mult / 100
    norm = abs(entry_vega)
    gross = fsum(x["options_pnl"] + x["futures_pnl"] for x in records)
    if not math.isclose(total, fsum(totals.values()), abs_tol=1e-7):
        raise ValueError("Greek reconciliation failed")
    return dict(
        mode="retrospective_only" if ceiling else "per_session_visible",
        basis_policy=policy,
        contract=underlying,
        lots=lots,
        multiplier=mult,
        days=records,
        assumptions=asdict(costs),
        net_cny=total,
        gross_cny=gross,
        cost_cny=-totals["fees"] - totals["slippage"],
        attribution_cny=totals,
        entry_vega_per_point=entry_vega,
        net_vol_points=total / norm if norm > 1e-8 else None,
        attribution_vol_points={k: v / norm for k, v in totals.items()} if norm > 1e-8 else None,
        hedge_turnover_lots=sum(abs(x["trade_lots"]) for x in records),
        closed=records[-1]["closed"],
    )
