"""Explicit local credit-account inputs. No broker, model or network access."""

import datetime as dt
import json
import os
import re
import sqlite3
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from .request import CST, STOCK, clock, day
from .store import _connect, _ts

D = Decimal
CENT = D("0.01")


def decimal(v):
    try:
        n = D(str(v))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("INVALID_NUMBER") from None
    if not n.is_finite() or abs(n) > D("1e16"):
        raise ValueError("INVALID_NUMBER")
    return n


def amount(x):
    return float(x.quantize(CENT, rounding=ROUND_HALF_UP))


def units(x):
    if type(x) is not int or not 0 <= x <= 10**12:
        raise ValueError("INVALID_SHARES")
    return x


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("DUPLICATE_FIELD")
    return dict(pairs)


def load_snapshot(path, req):
    src = Path(path)
    with src.open("rb") as file:
        raw = file.read(2000001)
        if len(raw) > 2000000:
            raise ValueError("OVERSIZE_SNAPSHOT")
        stamp = dt.datetime.fromtimestamp(os.fstat(file.fileno()).st_mtime, CST)
    obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique, parse_float=D)
    if not isinstance(obj, dict):
        raise ValueError("INVALID_ACCOUNT")
    if "balance" not in obj and any(
        key in obj for key in ("cash", "financing_debt", "net_assets", "market_value")
    ):
        raise ValueError("BALANCE_BLOCK_REQUIRED")
    date = day(obj.get("snapshot_date") or obj.get("_cost_basis_asof"))
    if obj.get("_cost_basis_asof") and date != day(obj["_cost_basis_asof"]):
        raise ValueError("CONFLICTING_DATES")
    if date > req["trade_date"]:
        raise ValueError("FUTURE_ACCOUNT")
    available = max(stamp, clock(obj["known_at"])) if "known_at" in obj else stamp
    if available.strftime("%Y%m%d") < date or available > clock(req["as_of"]):
        raise ValueError("ACCOUNT_NOT_VISIBLE")
    if obj.get("currency", "CNY") != "CNY":
        raise ValueError("UNSUPPORTED_CURRENCY")
    rows = obj["positions"]
    if not isinstance(rows, list) or not 0 < len(rows) <= 1000:
        raise ValueError("INVALID_POSITIONS")
    parts = {}
    for item in obj.get("_margin_split", []):
        if isinstance(item, str):
            continue
        if not isinstance(item, dict) or item["code"] in parts:
            raise ValueError("INVALID_SPLIT")
        parts[item["code"]] = item
    holdings = {}
    for p in rows:
        code = p["code"]
        kind = p["kind"]
        qty = units(p["qty"])
        if not STOCK.fullmatch(code) or code in holdings or not qty or kind not in ("stock", "etf"):
            raise ValueError("INVALID_POSITION")
        split = parts.get(code, p)
        fin = own = None
        if "financed" in split or "own" in split:
            fin = units(split["financed"])
            own = units(split["own"])
            if fin + own != qty or any(k in p and units(p[k]) != split[k] for k in ("financed", "own")):
                raise ValueError("SPLIT_MISMATCH")
        sector = p.get("sector") or "未分类"
        if not isinstance(sector, str):
            raise ValueError("INVALID_SECTOR")
        holdings[code] = dict(code=code, kind=kind, qty=qty, financed=fin, own=own, sector=sector)
    if parts and set(parts) != set(holdings):
        raise ValueError("INCOMPLETE_SPLIT")
    return raw, date, available.isoformat(timespec="seconds"), obj, holdings


def balances(obj, date, base, limits):
    # Never use financed-share market value as a loan balance.
    cash = debt = nav = net = mv = ratio = None
    basis = "unavailable"
    if "balance" in obj:
        b = obj["balance"]
        if not isinstance(b, dict) or set(b) - {
            "cash",
            "financing_debt",
            "net_assets",
            "market_value",
            "date",
        }:
            raise ValueError("UNSUPPORTED_BALANCE")
        if day(b.get("date", date)) != date:
            raise ValueError("BALANCE_DATE_MISMATCH")
        cash, debt, nav, mv = (
            decimal(b[k]) if b.get(k) is not None else None
            for k in ("cash", "financing_debt", "net_assets", "market_value")
        )
        if any(x is not None and x < 0 for x in (cash, debt, mv)):
            raise ValueError("INVALID_BALANCE")
        if mv is None:
            mv = base
        basis = "declared" if nav is not None else "derived"
        if cash is not None and debt is not None:
            net = debt - cash
            if mv is not None:
                if nav is not None and abs(mv - net - nav) > CENT:
                    raise ValueError("BALANCE_MISMATCH")
                if nav is None:
                    nav = mv - net
        elif mv is not None and nav is not None:
            net = mv - nav
    else:
        notes = obj.get("_account_metrics_" + date, [])
        if not isinstance(notes, list):
            raise ValueError("INVALID_NOTES")
        text = "\n".join(x for x in notes if isinstance(x, str)).replace(",", "").replace("，", " ")
        mv_hits = re.findall(r"(?m)^\s*总市值\s*([0-9]+(?:\.\d+)?)\s*元", text)
        ratios = re.findall(r"个股仓位合计\s*([0-9]+(?:\.\d+)?)\s*[%％]", text)
        if len(mv_hits) == 1:
            mv = decimal(mv_hits[0])
        if len(ratios) == 1 and mv is not None and "净资产" in text and "反解" in text:
            ratio = decimal(ratios[0])
            if ratio <= 0:
                raise ValueError("INVALID_RATIO")
            nav = mv * 100 / ratio
            net = mv - nav
            basis = "estimated_from_rounded_weights"
            limits.append("ESTIMATED_NAV_AND_NET_DEBT")
    if base is not None and mv is not None and abs(base - mv) > CENT:
        raise ValueError("SNAPSHOT_MV_MISMATCH")
    if base is None:
        limits.append("BASE_PRICES_INCOMPLETE")
    if nav is None:
        limits.append("NAV_UNAVAILABLE")
    elif nav <= 0:
        limits.append("NONPOSITIVE_NAV")
    if cash is None or debt is None:
        limits.append("CASH_OR_GROSS_DEBT_UNAVAILABLE")

    def val(n):
        return None if n is None else amount(n)

    return dict(
        date=date,
        basis=basis,
        market_value=val(mv),
        net_assets=val(nav),
        cash=val(cash),
        financing_debt=val(debt),
        net_debt=val(net),
        reported_weight_pct=float(ratio) if ratio is not None else None,
        market_value_to_nav=float(mv / nav) if nav and nav > 0 and mv else None,
    )


def portfolio(req, account):
    from .identity import digest, identify

    raw, date, known, obj, pos = load_snapshot(account, req)
    result: dict = dict(
        req,
        data={},
        status="LIMITED",
        limits=[],
        sources=[dict(source="local_account", field="positions", known_at=known)],
    )
    limits: list = result["limits"]
    out: dict = result["data"]
    asday = req["trade_date"]
    result["snapshot_digest"] = digest(raw)
    result["task_id"] = identify(result)
    if date != asday:
        limits.append("FROZEN_QUANTITIES_NOT_CURRENT_HOLDINGS")
    if any(p["financed"] is None for p in pos.values()):
        limits.append("MISSING_FINANCING_SPLIT")

    def prices(db, d):
        found = {}
        for code, p in pos.items():
            table = "fund_daily" if p["kind"] == "etf" else "daily"
            rows = _ts(db, dict(req, trade_date=d), table, "close", code, 2)
            if not rows or rows[0]["trade_date"] != d or not rows[0]["close"]:
                continue
            if len(rows) > 1 and rows[1]["trade_date"] == d:
                raise ValueError("AMBIGUOUS_QUOTE")
            x = decimal(rows[0]["close"])
            if x <= 0:
                continue
            found[code] = x
            result["sources"].append(
                dict(field=code, source=rows[0]["source"], trade_date=d, known_at=rows[0]["known_at"])
            )
        return found

    from .portfolio_risk import analyze, requested, returns_panel

    deep = requested(req["question"])
    panel = error = None
    try:
        with closing(_connect("TUSHARE")) as db:
            base_px = prices(db, date)
            px = base_px if date == asday else prices(db, asday)
            if deep and len(px) == len(pos):
                try:
                    panel, error = returns_panel(db, req, pos)
                except sqlite3.Error:
                    error = "RETURN_SOURCE_UNAVAILABLE"
    except (OSError, sqlite3.Error):
        base_px, px = {}, {}
        del result["sources"][1:]
        limits.append("TUSHARE_UNAVAILABLE")

    def total(quotes):
        return (
            sum((quotes[c] * p["qty"]).quantize(CENT, rounding=ROUND_HALF_UP) for c, p in pos.items())
            if len(quotes) == len(pos)
            else None
        )

    base = total(base_px)
    gross = total(px)
    from .credit import reconcile, verified_balance

    audit = reconcile(obj, date, asday, pos, base_px)
    out["credit_reconciliation"] = audit
    if audit["status"] == "RECONCILED":
        b = verified_balance(audit)
        if b["net_assets"] <= 0:
            limits.append("NONPOSITIVE_NAV")
    else:
        if "credit_statement" in obj or re.search("对账|信用账户|融资利息", req["question"]):
            limits.append("CREDIT_" + audit["status"])
        legacy = {} if "credit_statement" in obj else obj
        b = balances(legacy, date, base, limits)
    if (
        base is not None
        and b["market_value"] is not None
        and "securities" not in audit["checks"]
        and "credit_statement" not in obj
        and (obj.get("balance", {}).get("market_value") is not None or obj.get("_account_metrics_" + date))
    ):
        audit["checks"]["legacy_snapshot_total"] = dict(
            calculated=amount(base),
            reported=b["market_value"],
            difference=amount(base - decimal(b["market_value"])),
        )
    out["snapshot_balance"] = b
    out["positions_asof"] = date
    out["positions"] = list(pos.values())
    out["currency"] = "CNY"
    out["valuation"] = None
    if not gross:
        limits.append("INCOMPLETE_SAME_DAY_PRICES")
        out["missing_quotes"] = sorted(set(pos) - set(px))
    else:
        groups = {}
        kinds = {}
        values = []
        financed = D(0)
        nav = decimal(b["net_assets"]) if asday == date and b["net_assets"] is not None else None
        for code, p in pos.items():
            mv = (px[code] * p["qty"]).quantize(CENT, rounding=ROUND_HALF_UP)
            values.append(mv)
            if p["financed"] is not None:
                financed += px[code] * p["financed"]
            p.update(
                close=float(px[code]),
                market_value=amount(mv),
                weight_mv=float(mv / gross),
                weight_nav=float(mv / nav) if nav and nav > 0 else None,
            )
            for group, key in ((groups, p["sector"]), (kinds, p["kind"])):
                group[key] = group.get(key, D(0)) + mv

        def breakdown(g):
            return {k: dict(market_value=amount(v), weight_mv=float(v / gross)) for k, v in sorted(g.items())}

        out["valuation"] = dict(
            trade_date=asday,
            market_value=amount(gross),
            financed_share_mv=None if "MISSING_FINANCING_SPLIT" in limits else amount(financed),
            by_sector=breakdown(groups),
            by_kind=breakdown(kinds),
            top1_weight=float(max(values) / gross),
            top3_weight=float(sum(sorted(values, reverse=True)[:3]) / gross),
            hhi=float(sum((x / gross) ** 2 for x in values)),
            long_only_loss_if_down_1pct=amount(gross / 100),
            net_assets=b["net_assets"] if asday == date else None,
            market_value_to_nav=b["market_value_to_nav"] if asday == date else None,
        )
    if deep:
        analyze(result, obj, pos, panel, error)
    if out["valuation"] and re.search("穿透|重合|重复敞口|主题|AI硬件|底层|下跌|回撤", req["question"], re.I):
        from .exposure import decompose

        try:
            with closing(_connect("TUSHARE")) as exposure_db:
                decompose(exposure_db, req, obj, pos, result)
        except (sqlite3.Error, OSError):
            limits.append("LOOKTHROUGH_SOURCE_UNAVAILABLE")
    if re.search("AI|硬件|穿透", req["question"], re.I) and (
        not out.get("underlying_exposure")
        or out["underlying_exposure"]["allocated_themes"]["unknown"] > 1e-10
    ):
        limits.append("THEME_LOOKTHROUGH_REQUIRED")
    if "options" in req["modules"]:
        limits.append("ETF_CHAIN_AND_HEDGE_TERMS_REQUIRED")
        result["status"] = "NEEDS_INPUT"
    elif not limits:
        result["status"] = "OK"
    return result
