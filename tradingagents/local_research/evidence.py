"""Build an immutable, minimal, public evidence set. Never accept caller-authored reports."""

import json
import math
import re
from pathlib import Path

from . import critic, feedback
from .identity import digest, encoded, identify
from .request import clock, route
from .store import research


def checksum(obj):
    return digest(encoded(obj))


def public_request(
    question, as_of, *, trade_date=None, symbol=None, task=None, intent="auto", iv_mode="auto"
):
    r = route(
        question, as_of, trade_date=trade_date, symbol=symbol, task=task, intent=intent, iv_mode=iv_mode
    )
    if (
        not r["modules"]
        or not set(r["modules"]) <= {"equity", "etf", "commodity", "options"}
        or r["symbol"] == "PORTFOLIO"
    ):
        raise ValueError("public instruments only")
    if clock(r["as_of"]) > clock(feedback.stamp()):
        raise ValueError("future cutoff")
    return r


def _load(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 8_000_000:
        raise ValueError("invalid experiment file")
    return json.loads(path.read_bytes())


def reviewed(path, packet, archive_pin=None):
    """Live attach by default. An explicit previously recorded full digest allows negative-only replay."""
    path = Path(path)
    if not archive_pin:
        record = critic.attach(path, packet)
        return dict(
            record,
            verification="source_rechecked",
            target=critic.SPEC["target"],
            sample_end=critic.SPEC["stop"],
        )
    if not re.fullmatch("[0-9a-f]{64}", archive_pin):
        raise ValueError("invalid archive digest")
    obs = _load(path / "observations.json")
    frozen = _load(path.parent / "input" / "frozen.json")
    event = _load(path / "evidence.json")
    metrics = _load(path / "metrics.json")
    predictions = _load(path / "predictions.json")
    if checksum([obs, frozen, event, metrics, predictions]) != archive_pin:
        raise ValueError("archive digest mismatch")
    if (
        packet["modules"] != ["equity"]
        or packet.get("relation")
        or packet["symbol"] != critic.SPEC["symbol"]
        or packet["trade_date"] < critic.SPEC["stop"]
    ):
        raise ValueError("archive scope mismatch")
    if (
        not clock(obs["as_of"])
        <= clock(frozen["registered_at"])
        <= clock(event["reviewed_at"])
        <= clock(packet["as_of"])
        <= clock(feedback.stamp())
    ):
        raise ValueError("archive time mismatch")
    worker = Path(__file__).resolve().parents[2] / "scripts" / "alpha8f_worker.py"
    if (
        digest(worker.read_bytes()) != event["code_digest"]
        or event["status"] != "analyzed"
        or not re.fullmatch("cpu-[a-zA-Z0-9-]+", event["cpu_job"])
        or frozen["design"] != critic.SPEC
        or frozen["input_digest"] != checksum(obs)
        or obs != _load(path.parent / "input" / "observations.json")
        or critic.samples(obs) != (frozen["train"], frozen["test"], frozen["excluded"])
    ):
        raise ValueError("archive source mismatch")
    check = critic.audit(obs, metrics, predictions)
    if check != event["review"] or check["verdict"] != "REJECTED":
        raise ValueError("only independently reproduced negative evidence permitted")
    return dict(
        check,
        scope=packet["symbol"],
        reviewed_at=event["reviewed_at"],
        hypothesis=critic.SPEC["hypothesis"],
        falsifier=critic.SPEC["falsifier"],
        target=critic.SPEC["target"],
        sample_end=critic.SPEC["stop"],
        verification="pinned_historical_negative_only",
        archive_digest=archive_pin,
    )


# Numeric fields only. Local free text, broker information, paths, raw filings and task labels stay off the wire.
FIELDS = {
    "price": "close",
    "valuation": "pe_ttm pb market_cap_cny",
    "financials": (
        "ttm.parent_profit ttm.revenue quality.liabilities_to_assets ytd.parent_profit.amount "
        "ytd.parent_profit.yoy_pct ytd.revenue.amount ytd.revenue.yoy_pct"
    ),
    "valuation_history": "observations pe_ttm.n pe_ttm.median pe_ttm.rank_pct pb.n pb.median pb.rank_pct",
    "peers": "universe_ex_target pe_ttm.n pe_ttm.median pe_ttm.rank_pct pb.n pb.median pb.rank_pct",
    "future": "close settle oi vol",
    "weekly_stock": "computed_change",
    "warrants": "volume change",
    "basis": "legs.anchor.spot_minus_futures",
    "supply_demand": "refined_production refined_usage refined_balance sa_refined_balance",
    "volatility": "atm_iv term_trading_days rv_term spread_term_vp",
    "contract_rv": "value observations annualization",
    "seat_positioning": "long_lots short_lots net_lots oi_lots net_share_pct",
    "spot": "value",
    "premium_reference": "last_matched.close last_matched.unit_nav last_matched.premium_pct prior_pairs prior_median_pct",
    "lookthrough": "covered_pct unexplained_pct count",
    "requested_window": "change_pct n rv",
    "overlap": "common_weight_pct count",
    "futures_trend": "windows.5.price_change_pct windows.20.price_change_pct",
    "nav": "unit_nav",
    "holders": "",
    "float_holders": "",
}


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def _values(field, row):
    out = {}
    for key in FIELDS[field].split():
        value = row
        for part in key.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if number(value):
            out[key] = value
    if field in ("holders", "float_holders") and row.get("rows"):
        out["reported_count"] = len(row["rows"])
    return out


def prepare(
    question,
    as_of,
    *,
    trade_date=None,
    symbol=None,
    intent="auto",
    task=None,
    alpha=None,
    archive_pin=None,
    experience=None,
    iv_mode="auto",
):
    args = dict(trade_date=trade_date, symbol=symbol, intent=intent, task=task, iv_mode=iv_mode)
    r = public_request(question, as_of, **args)
    if archive_pin and not alpha:
        raise ValueError("archive requires an experiment")
    from .native_review import native_prepare

    native = native_prepare(r, question, as_of, args, extras=(alpha, archive_pin, experience))
    if native is not None:
        return native
    packet = research(question, as_of, **args)
    if (r["modules"] == ["commodity", "options"] or r.get("product") in ("AU", "AG", "AL")) and not r.get(
        "relation"
    ):
        for problem in packet.get("limits", []):
            if re.fullmatch(
                r"(TUSHARE|METALS|SHFE_OPTIONS):(?:IO_FAILURE|DatabaseError|OSError|PermissionError)", problem
            ):
                raise ValueError("source unavailable: " + problem)
    if (
        packet.get("task_id") != identify(r)
        or identify(packet) != identify(r)
        or packet.get("status") not in {"OK", "LIMITED"}
        or any(k in packet for k in ("local_state", "snapshot_digest", "account"))
    ):
        raise ValueError("invalid public request")
    data = packet["data"]
    sources = packet["sources"]
    version = checksum([sources, data])
    day = r["trade_date"]
    cut = r["as_of"]
    targets = r.get("targets", [r["symbol"]])
    if packet["vintage"]["source_versions_sha256"] != version or not sources:
        raise ValueError("unverified data")
    if any(clock(t["known_at"]) > clock(cut) or t.get("business_day", "") > day for t in sources):
        raise ValueError("late evidence")
    cards = {}
    constraints = []
    limits = list(packet["limits"])
    scope = dict(
        symbols=targets,
        day=day,
        as_of=cut,
        modules=r["modules"],
        relation=r.get("relation"),
        mode=packet["vintage"]["mode"],
    )
    if "iv_mode" in r:
        scope["iv_mode"] = r["iv_mode"]
        if r["iv_mode"] == "review":
            scope["mode"] = "retrospective"
    scope["focus"] = [
        label
        for label, pattern in (
            ("earnings", "盈利|财报|利润"),
            ("valuation", "估值|市盈率"),
            ("technical", "趋势|技术|量价"),
            ("supply", "供需|库存|基差"),
            ("volatility", "波动率|隐波|IV"),
            ("fund", "穿透|净值|重合"),
            ("forecast_review", "预测|AlphaLab|反证|实验"),
        )
        if re.search(pattern, question, re.I)
    ]
    if alpha and "forecast_review" not in scope["focus"]:
        scope["focus"].append("forecast_review")
    if not all(re.fullmatch(r"[A-Z0-9.]{1,18}", x) for x in targets):
        raise ValueError("unsupported target")

    def add(field, leg, values, refs, use="observation", period=None):
        if not refs or not values:
            return
        known = max(t["known_at"] for t in refs)
        item = dict(
            field=field,
            scope=leg,
            period=period or day,
            known_at=known,
            source=sorted({t["source"] for t in refs}),
            values=values,
            use=use,
        )
        ident = "E" + checksum([scope, item])[:10]
        cards[ident] = item
        if use != "observation" and ident not in constraints:
            constraints.append(ident)

    if r.get("product") == "AU" and not r.get("relation"):
        from .gold_macro import publish

        publish(data, r["symbol"], day, cut, add)
    if r.get("product") == "AG" and not r.get("relation"):
        from .silver_factors import publish as publish_silver

        publish_silver(data, r["symbol"], day, cut, add)
    if r.get("product") == "AL" and r.get("contract") and not r.get("relation"):
        from .aluminum_chain import publish as publish_aluminum

        publish_aluminum(data, r["symbol"], day, cut, add)
    legs = data.get("legs") or {r["symbol"]: {"observations": data}}
    anchors = set()
    for leg, part in legs.items():
        row = part["observations"]
        refs = [x for x in sources if x.get("leg", r["symbol"]) == leg]
        for field in FIELDS:
            val = row.get(field)
            if not isinstance(val, dict):
                continue
            source_field = "statement_versions" if field == "financials" else field
            found = [t for t in refs if t["field"] == source_field]
            if not found:
                continue
            period = (
                val.get("trade_date")
                or val.get("period")
                or val.get("end_date")
                or val.get("last_matched", {}).get("date")
                or val.get("nav_date")
                or val.get("report_date")
                or val.get("inventory_date")
                or val.get("stock_date")
                or val.get("week_date")
                or val.get("week_end")
            )
            if field in ("price", "future") and val.get("trade_date") == day and number(val.get("close")):
                anchors.add(leg)
            if field in ("valuation_history", "peers"):
                period = val.get("through") if field == "valuation_history" else val.get("trade_date")
                if period != day or row.get("valuation", {}).get("trade_date") != day:
                    continue
            if field == "warrants" and (period or "").replace("-", "") != day:
                continue
            if field == "volatility":
                if (
                    not val.get("verification", {}).get("verified")
                    or not val.get("legs_verified")
                    or "FORWARD_CLOSE_MISMATCH" in limits
                    or "UNALIGNED_CONTRACT_OR_DAY" in limits
                ):
                    continue
                found += [x for x in refs if x["field"] in ("future", "mapping")]
                if "rv_term" in val:
                    found += [x for x in refs if x["field"] == "contract_rv"]
            values = _values(field, val)
            if r.get("product") == "AL" and field in ("weekly_stock", "warrants"):
                if val.get("unit") != "吨":
                    raise ValueError("aluminum inventory unit")
                if field == "weekly_stock" and number(val.get("stock")):
                    values["stock"] = val["stock"]
                    if val.get("previous_report_date"):
                        values["prior_day"] = int(val["previous_report_date"].replace("-", ""))
                    if "WEEKLY_STOCK_CHANGE_MISMATCH" in limits:
                        values.pop("computed_change", None)
            if field == "weekly_stock" and r.get("product") == "AG":
                if val.get("unit") != "千克" or not number(val.get("stock")):
                    continue
                values.update(stock=val["stock"])
            if field == "contract_rv":
                if val.get("contract") != leg or period != day or val.get("annualization") != 252:
                    raise ValueError("wrong RV contract or day")
                values.update(start=int(val["first"]), end=int(day), frequency_days=1)
            add(field, leg, values, found, period=period)
        if "financials" in row:
            review = row.get("equity_review", {})
            found = [t for t in refs if t["field"] == "equity_review"]
            if review and (not found or review["end"] != row["financials"]["period"] or review["end"] > day):
                raise ValueError("misaligned equity evidence")
            for name in ("quarterly", "previous_quarter", "profit_bridge", "cash_coverage"):
                values = {k: round(v, 6) for k, v in review.get(name, {}).items() if number(v)}
                if name == "cash_coverage" and len(values) != 3:
                    limits.append("CASH_COVERAGE_UNAVAILABLE")
                    continue
                add(
                    name,
                    leg,
                    values,
                    found,
                    period=review.get("previous_end" if name == "previous_quarter" else "end"),
                )
    if r["modules"] == ["commodity", "options"] and not r.get("relation"):
        from .option_panel import enrich

        enrich(r, data, limits, add)
    if r.get("relation") == "fund_overlap" and "overlap" in data:
        anchors.update(targets)
    if set(targets) != anchors or not cards:
        missing = ",".join(sorted(set(targets) - anchors)) or "empty evidence"
        raise ValueError(f"missing exact market anchor: {missing} on {day} by {cut}")
    if "calendar_spread" in data:
        add(
            "left_minus_right",
            targets,
            {"quoted_units": data["calendar_spread"]["left_minus_right"]},
            [x for x in sources if x["field"] == "future"],
        )
    for pair in data.get("joint_analysis", {}).get("pairs", []):
        add(
            "return_co_movement",
            [pair["x"], pair["y"]],
            {k: pair[k] for k in ("correlation", "beta", "n", "half_betas", "sign_stable")},
            [x for x in sources if x["field"] == "return_window"],
            "descriptive_only",
        )
    if "options" in r["modules"] and not any(c["field"] == "volatility" for c in cards.values()):
        limits.append("NO_VERIFIED_OPTION_SIGNAL")
    if alpha:
        review = reviewed(alpha, packet, archive_pin)
        add(
            "alphalab",
            review["scope"],
            {
                k: review[k]
                for k in (
                    "hypothesis",
                    "target",
                    "falsifier",
                    "train_n",
                    "test_n",
                    "rmse",
                    "baseline_rmse",
                    "mean_baseline_rmse",
                    "half_mse_gains",
                    "worst_leave_one_out_gain",
                    "verdict",
                    "verification",
                    "evidence_digest",
                )
            },
            [dict(source="AlphaLab.independent_review", known_at=review["reviewed_at"])],
            "veto" if review["verdict"] == "REJECTED" else "research_only",
            review["sample_end"],
        )
    if (
        experience
        and r["modules"] in (["equity"], ["etf"])
        and not r.get("relation")
        and re.search("预测|回顾|复盘|表现|反馈", question)
    ):
        for x in sorted(feedback.recall(experience, packet), key=lambda v: v["reviewed_at"])[-3:]:
            add(
                "scored_forecast",
                r["symbol"],
                {
                    k: x[k]
                    for k in ("forecast_pct", "actual", "absolute_error", "beats_zero", "direction_correct")
                },
                [dict(source="rescored." + x["reference"], known_at=x["reviewed_at"])],
                "descriptive_only",
                x["target"],
            )
    # A remembered forecasting failure is not a veto on an unrelated valuation.
    # Recall a hypothesis only on explicit request, never on ticker alone.
    if experience and (
        alpha
        or re.search(
            r"AlphaLab|滞后八(?:个)?交易日|滞后8(?:个)?交易日|五日收益预测|五日累计收益预测", question, re.I
        )
    ):
        attached = {c["values"]["evidence_digest"] for c in cards.values() if c["field"] == "alphalab"}
        for item in previous_experiments(experience, packet):
            if item["digest"] in attached:
                continue
            add(
                "historical_veto",
                r["symbol"],
                dict(
                    evidence_digest=item["digest"],
                    verdict="REJECTED",
                    target=critic.SPEC["target"],
                    hypothesis=critic.SPEC["hypothesis"],
                    verification="prior_negative_only",
                ),
                [dict(source="decision." + item["reference"], known_at=item["recorded"])],
                "veto",
                item["period"],
            )
    out = dict(
        schema="review.v1",
        task_id=packet["task_id"],
        vintage=version,
        scope=scope,
        cards=cards,
        required_constraints=constraints,
        limits=sorted(set(limits)),
    )
    if r["modules"] == ["equity"] and not r.get("relation") and "valuation" in scope["focus"]:
        from .equity_review import sensitivity

        scenario = sensitivity(cards)
        if scenario:
            out["sensitivity"] = scenario
    if r["modules"] == ["commodity", "options"] and not r.get("relation"):
        out["vintage"] = checksum([version, cards, out["limits"]])
    out["packet_id"] = checksum(out)
    return out


def previous_experiments(root, req):
    """Only immutable, scoped counterevidence from a completed prior review; never replay free text."""
    if req["modules"] != ["equity"] or req.get("relation"):
        return []
    out = {}
    dest = feedback.folder(root) / "decision"
    if dest.is_symlink():
        raise ValueError("unsafe history")
    for path in sorted(dest.glob("*.json")):
        rec = feedback.read(root, "decision", path.stem)
        if (
            rec["status"] != "REVIEWED"
            or rec["task_id"] == req["task_id"]
            or clock(rec["recorded"]) > clock(req["as_of"])
        ):
            continue
        prev = rec["packet"]
        scope = prev["scope"]
        if (
            scope["symbols"] != [req["symbol"]]
            or scope["modules"] != ["equity"]
            or scope["day"] > req["trade_date"]
            or clock(scope["as_of"]) > clock(req["as_of"])
        ):
            continue
        if (
            prev["packet_id"] != checksum({k: v for k, v in prev.items() if k != "packet_id"})
            or rec["task_id"] != prev["task_id"]
        ):
            raise ValueError("invalid historical evidence")
        for ref in rec["decision"].get("excluded_signals", []):
            if prev["cards"][ref]["field"] == "historical_veto":
                continue  # No recursive propagation.
            card = prev["cards"][ref]
            v = card["values"]
            if (
                card["field"] not in ("alphalab", "historical_veto")
                or card["use"] != "veto"
                or v["verdict"] != "REJECTED"
                or card["scope"] != req["symbol"]
                or card["period"] > req["trade_date"]
                or clock(card["known_at"]) > clock(scope["as_of"])
                or ref not in prev["required_constraints"]
            ):
                raise ValueError("invalid historical veto")
            if (
                not rec["turns"]
                or rec["decision"]["final_trade_decision"] != "NO_SIGNAL"
                or rec["decision"]["execution_allowed"] is not False
                or rec["turns"][-1]["role"] != "Portfolio Manager"
            ):
                raise ValueError("incomplete historical veto")
            if not rec["turns"] or any(
                ref not in t["opinion"]["constraints"]
                or ref in t["opinion"]["supports"]
                or t["packet_id"] != prev["packet_id"]
                for t in rec["turns"]
            ):
                raise ValueError("unacknowledged veto")
            # A recalled result is a restriction only. Do not reuse opinions, prices, predictions, model text or scores.
            key = v["evidence_digest"]
            if not re.fullmatch("[0-9a-f]{64}", key):
                raise ValueError("bad historical key")
            if key not in out or out[key]["recorded"] < rec["recorded"]:
                out[key] = dict(
                    reference=path.stem, recorded=rec["recorded"], digest=key, period=card["period"]
                )
    return list(out.values())
