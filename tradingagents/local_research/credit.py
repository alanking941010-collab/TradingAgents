"""Local credit statement checks, in CNY. Never derive cash or principal from weights."""

from decimal import ROUND_HALF_UP
from decimal import Decimal as D

from .portfolio import CENT, amount, decimal
from .request import day

REQUIRED = (
    "market_value",
    "cash",
    "other_assets",
    "financing_principal",
    "accrued_interest",
    "other_liabilities",
    "total_assets",
    "total_liabilities",
    "net_assets",
)


def cents(v):
    value = decimal(v)
    if value != value.quantize(CENT):
        raise ValueError("NON_CENT_STATEMENT")
    return value


def reconcile(obj, date, trade, positions, prices):
    statement = obj.get("credit_statement", {})
    if not isinstance(statement, dict) or set(statement) - set(REQUIRED) - {"date", "lines"}:
        raise ValueError("INVALID_CREDIT_STATEMENT")
    if statement and ("date" not in statement or day(statement["date"]) != date):
        raise ValueError("CREDIT_DATE_MISMATCH")
    v = {k: cents(statement[k]) for k in REQUIRED if statement.get(k) is not None}
    if any(val < 0 and k != "net_assets" for k, val in v.items()):
        raise ValueError("NEGATIVE_CREDIT_COMPONENT")
    missing = [k for k in REQUIRED if k not in v]
    checks = {}

    def compare(key, calc, reported):
        checks[key] = dict(
            calculated=amount(calc), reported=amount(reported), difference=amount(calc - reported)
        )

    lines = statement.get("lines", {})
    detail = {}
    mv = D(0)
    if not isinstance(lines, dict) or set(lines) - set(positions):
        raise ValueError("INVALID_BROKER_LINES")
    for code, p in positions.items():
        x = lines.get(code)
        price = prices.get(code)
        value = (price * p["qty"]).quantize(CENT, rounding=ROUND_HALF_UP) if price else None
        if value is not None:
            mv += value
        else:
            missing.append("price:" + code)
        if p["financed"] is None:
            missing.append("split:" + code)
        if x is None:
            missing.append("line:" + code)
            continue
        if (
            not isinstance(x, dict)
            or type(x.get("qty")) != int
            or x["qty"] <= 0
            or cents(x["market_value"]) < 0
        ):
            raise ValueError("INVALID_BROKER_LINE")
        diff = x["qty"] - p["qty"]
        detail[code] = dict(
            qty_difference=diff,
            mv_difference=amount(cents(x["market_value"]) - value) if value is not None else None,
        )
    if len(prices) == len(positions) and "market_value" in v:
        compare("securities", mv, v["market_value"])
    if len(lines) == len(positions) and "market_value" in v:
        compare("line_sum", sum(cents(x["market_value"]) for x in lines.values()), v["market_value"])
    for name, keys, signs in [
        ("total_assets", REQUIRED[:3], (1, 1, 1)),
        ("total_liabilities", REQUIRED[3:6], (1, 1, 1)),
        ("net_assets", ("total_assets", "total_liabilities"), (1, -1)),
    ]:
        if name in v and all(k in v for k in keys):
            compare(name, sum(v[k] * sign for k, sign in zip(keys, signs)), v[name])
    legacy = obj.get("balance", {})
    if isinstance(legacy, dict) and legacy.get("date") is not None and day(legacy["date"]) != date:
        raise ValueError("BALANCE_DATE_MISMATCH")
    if not isinstance(legacy, dict):
        raise ValueError("UNSUPPORTED_BALANCE")
    for k in ("cash", "net_assets", "market_value"):
        if k in v and legacy.get(k) is not None:
            compare("balance_" + k, v[k], cents(legacy[k]))
    if legacy.get("financing_debt") is not None and "financing_principal" in v:
        compare("balance_principal", v["financing_principal"], cents(legacy["financing_debt"]))
    failed = any(x["difference"] for x in checks.values()) or any(
        x["qty_difference"] or x["mv_difference"] for x in detail.values()
    )
    status = "MISMATCH" if failed else "INCOMPLETE" if missing else "RECONCILED"
    return dict(
        status=status,
        snapshot_date=date,
        valuation_date=trade,
        applies_to_valuation=date == trade and status == "RECONCILED",
        missing=missing,
        checks=checks,
        lines=detail,
        reported={k: amount(x) for k, x in v.items()},
        priced_count=len(prices),
        positions_count=len(positions),
        basis="broker lines minus snapshot marks; totals calculated minus reported; snapshot day only",
    )


def verified_balance(audit):
    v = audit["reported"]
    nav = v["net_assets"]
    mv = v["market_value"]
    return dict(
        v,
        date=audit["snapshot_date"],
        basis="reconciled_statement",
        financing_debt=v["financing_principal"],
        net_debt=amount(decimal(v["total_liabilities"]) - decimal(v["cash"])),
        reported_weight_pct=None,
        market_value_to_nav=mv / nav if nav > 0 else None,
    )
