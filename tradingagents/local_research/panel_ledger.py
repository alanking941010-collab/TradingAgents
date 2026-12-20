"""Fixed-strike, single-month retrospective straddle marks. No account or orders."""

import math

from .iv_verification import RATE, positive, price, solve
from .metal_specs import profile
from .store import _stamp


def require(ok):
    if not ok:
        raise ValueError("incomplete dated straddle inputs")


def delta(f, k, n, cp, premium):
    tau = n / 252
    require(positive(premium) and premium > math.exp(-RATE * tau) * max(0, cp * (f - k)))
    sig = solve(f, k, tau, cp, premium)
    require(positive(sig) and abs(price(f, k, tau, sig, cp) - premium) < 1.1e-7)
    width = sig * math.sqrt(tau)
    d1 = math.log(f / k) / width + width / 2
    return math.exp(-RATE * tau) * cp * math.erfc(-cp * d1 / math.sqrt(2)) / 2


def ledger(days, quotes, expiry, term, cutoff, contract, basis):
    spec = profile(contract)
    lots, multiplier = 10, spec.multiplier
    option_cost, future_cost = spec.option_side, spec.future_side
    require(len(days) == 6 and basis in ("close", "settle") and term >= 1)
    groups = {}
    times = []
    for row in quotes:
        for key in ("q_at", "c_at", "repair"):
            if key == "repair" and row[key] is None:
                continue
            at = _stamp(row[key])
            require(at and at <= cutoff)
            times.append(at)
        key = (row["day"], row["k"], row["side"])
        require(key not in groups)
        require(row["symbol"] == contract and row["expiry"] == expiry and row["mult"] == multiplier)
        require(
            row["side"] in ("C", "P")
            and positive(row["k"])
            and row["code"] == contract + row["side"] + f"{row['k']:g}" + ".SHF"
        )
        groups[key] = row
    strikes = [
        k
        for day, k, cp in groups
        if day == days[0]["trade_date"]
        and cp == "C"
        and (day, k, "P") in groups
        and (
            not contract.startswith(("AU", "AG", "AL"))
            or all(positive(groups[day, k, side]["vol"]) for side in ("C", "P"))
        )
    ]
    require(strikes)
    strike = min(strikes, key=lambda k: (abs(k - days[0]["close"]), k))
    marks = []
    prior_day = ""
    for i, bar in enumerate(days):
        day = bar["trade_date"]
        f = bar[basis]
        require(
            day > prior_day
            and bar["ts_code"] == contract + ".SHF"
            and bar["known_at"] <= cutoff
            and positive(f)
            and positive(bar["vol"])
        )
        prior_day = day
        times.append(bar["known_at"])
        premium = exposure = 0
        for cp, right in [(1, "C"), (-1, "P")]:
            leg = groups.get((day, strike, right))
            require(leg and positive(leg["vol"]))
            exposure += delta(f, strike, term + 5 - i, cp, leg[basis])
            premium += leg[basis]
        marks.append((int(day), f, premium, round(-lots * exposure) if i < 5 else 0))
    option = lots * multiplier * (marks[-1][2] - marks[0][2])
    held = turnover = futures = 0
    path = {}
    for i, (day, f, premium, position) in enumerate(marks):
        change = position - held
        turnover += abs(change)
        futures -= multiplier * change * f
        path[f"day_{i}"] = day
        path[f"hedge_{i}"] = position
        if contract.startswith(("AU", "AG", "AL")):
            path[f"future_{i}"] = f
            path[f"premium_{i}"] = premium
        if i:
            path[f"gross_{i}"] = multiplier * (
                held * (f - marks[i - 1][1]) + lots * (premium - marks[i - 1][2])
            )
        held = position
    gross = option + futures
    fees = 4 * lots * option_cost + turnover * future_cost
    require(math.isclose(gross, math.fsum(path[f"gross_{i}"] for i in range(1, 6)), abs_tol=1e-6))
    return dict(
        strike=strike,
        lots_per_leg=lots,
        **{spec.lot_key: multiplier},
        option_per_side=option_cost,
        future_per_side=future_cost,
        turnover=turnover,
        option=option,
        futures=futures,
        fees=fees,
        buyer_net=gross - fees,
        seller_net=-gross - fees,
        **path,
    ), max(times)
