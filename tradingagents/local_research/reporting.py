"""On-demand local reports: freeze a research snapshot, then render both outputs from it."""

import datetime as dt
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .identity import digest, encoded, identify
from .request import CST, clock, day
from .store import research


def check(ok, message="report input mismatch"):
    if not ok:
        raise ValueError(message)


def date_str(x):
    return dt.datetime.strptime(day(x), "%Y%m%d").date().isoformat()


def fmt(v, places=2, scale=1, unit=""):
    if v is None:
        return "未取得"
    check(not isinstance(v, bool) and math.isfinite(float(v)))
    return f"{float(v) * scale:,.{places}f}" + unit


def metric(data, key):
    return data.get(key) or {}


def section(p, private):
    data = p["data"]
    symbol = p["symbol"]
    d = p["trade_date"]
    mods = p["modules"]
    rows = []
    refs = []
    warnings = []
    check(p["task_id"] == identify(p), "task changed")
    check(p["status"] in ("OK", "LIMITED") and p["sources"], "no visible evidence")
    check(
        not any(
            k in p
            for k in (
                "local_state",
                "reviewed_experiment",
                "forecast_ref",
                "reviewed_experience",
                "review_ref",
                "snapshot",
            )
        )
    )
    for src in p["sources"]:
        check(clock(src["known_at"]) <= clock(p["as_of"]), "future source")
        check(re.fullmatch(r"[A-Za-z0-9_.+]+", src["source"]))
    version = digest(encoded([p["sources"], data]))
    if private:
        check(mods == ["portfolio"] and symbol == "PORTFOLIO" and p.get("snapshot_digest"))
    else:
        check(
            "portfolio" not in mods
            and "snapshot_digest" not in p
            and not {"positions", "snapshot_balance", "credit_reconciliation"} & data.keys()
        )
        check(all(src["source"] != "local_account" for src in p["sources"]))
        check(p["vintage"]["source_versions_sha256"] == version, "source version changed")

    def source(key, same_day=False):
        obj = metric(data, key)
        if not obj:
            return {}
        matches = [
            s
            for s in p["sources"]
            if s["field"] == key and s["source"] == obj["source"] and s["known_at"] == obj["known_at"]
        ]
        check(len(matches) == 1, "source missing or ambiguous: " + key)
        if same_day and obj.get("trade_date") != d:
            warnings.append("缺少当日行情，未采用前日数值。")
            return {}
        if mods[0] in ("equity", "etf"):
            check(obj.get("ts_code", symbol) == symbol)
        refs.append(matches[0])
        return obj

    def add(name, value, note):
        rows.append([name, str(value), note])

    if mods == ["equity"]:
        title = "股票估值与盈利"
        label = "A 股"
        price = source("price", True)
        val = source("valuation", True)
        inc = source("income")
        cash = source("cashflow")
        if inc:
            check(inc["end_date"] <= d and inc["released"] <= d, "late financial release")
        period = date_str(inc["end_date"]) if inc else "未取得"
        if price and val:
            check(math.isclose(price["close"], val["close"], abs_tol=1e-8))
        pe = fmt(val.get("pe_ttm"), 2, 1, " 倍")
        pb = fmt(val.get("pb"), 2, 1, " 倍")
        headline = f"滚动市盈率：{pe}，市净率：{pb}。"
        add("收盘价", fmt(price.get("close")), "元 / 股")
        add("滚动市盈率", pe, "最近四季盈利口径")
        add("市净率", pb, "收盘价相对每股净资产")
        add("营业收入", fmt(inc.get("revenue"), 2, 1e-8, " 亿元"), "年初至 " + period)
        add("归母净利润", fmt(inc.get("n_income_attr_p"), 2, 1e-8, " 亿元"), "年初至 " + period)
        if cash:
            check(cash["end_date"] <= d and cash["released"] <= d)
        add(
            "经营现金流净额",
            fmt(cash.get("n_cashflow_act"), 2, 1e-8, " 亿元"),
            "年初至 " + date_str(cash["end_date"]) if cash else "缺少现金流量表",
        )
        note = "估值按行情日收盘价计算。利润和现金流为年初以来的累计值，不能直接当作全年盈利。"
        if inc:
            note += " 本期利润表披露日为 " + date_str(inc["released"]) + "。"
    elif mods == ["etf"]:
        title = "基金价格与净值"
        label = "ETF"
        price = source("price", True)
        nav = source("nav")
        ref = source("premium_reference")
        matched = price and nav and nav["nav_date"] == d and nav.get("unit_nav", 0) > 0
        add("收盘价", fmt(price.get("close"), 3), "元 / 份")
        add("同日单位净值", fmt(nav["unit_nav"], 4) if matched else "缺少同日净值", "元 / 份")
        if matched:
            pct = (price["close"] / nav["unit_nav"] - 1) * 100
            check(
                p.get("data", {}).get("premium_pct") is not None
                and math.isclose(pct, data["premium_pct"], abs_tol=1e-7)
            )
            headline = (
                "收盘价相对同日净值" + ("溢价" if pct >= 0 else "折价") + fmt(abs(pct), 2, 1, "%") + "。"
            )
            add("收盘折溢价", fmt(pct, 2, 1, "%"), "收盘价 ÷ 同日净值 − 1")
            if clock(nav["known_at"]).date() > clock(d).date():
                warnings.append("同日净值在行情日之后入库，只能事后复核。")
        else:
            headline = "缺少同日净值，未计算当日折溢价。"
            add("收盘折溢价", "未计算", "仅配对相同业务日")
        if ref.get("prior_median_pct") is not None:
            add(
                "历史中位数",
                fmt(ref["prior_median_pct"], 2, 1, "%"),
                f"此前 {int(ref['prior_pairs'])} 个配对日",
            )
            if matched:
                add(
                    "相对历史中位数",
                    fmt(pct - ref["prior_median_pct"], 2, 1, " 个百分点"),
                    "本次折溢价减历史中位数",
                )
        note = "收盘折溢价不能代表盘中可交易价差。跨境产品还需核对境外市场交易时段和汇率。"
        if "NO_VISIBLE_HOLDINGS" in p["limits"]:
            warnings.append("未取得可见的底层持仓。")
    elif mods == ["commodity"]:
        title = "期现价差与库存"
        label = "商品"
        f = source("future", True)
        spot = source("spot", True)
        w = source("warrants", True)
        stock = source("weekly_stock")
        bal = source("supply_demand")
        check(
            f
            and f["ts_code"].startswith(p["product"])
            and (not p.get("contract") or f["ts_code"] == p["contract"]),
            "exact futures close unavailable",
        )
        if p.get("product") in ("CU", "AL"):
            check(not spot or spot["unit"] == "CNY/t")
        if p.get("product") == "AL":
            check(not w or w["unit"] == "吨")
            check(not stock or stock["unit"] == "吨")
        if p.get("product") == "AU":
            check(not spot or spot["unit"] == "CNY/g")
            check(not w or w["unit"] == "千克")
        silver = p.get("product") == "AG"
        if silver:
            check(not spot or spot["unit"] == "CNY/kg")
            check(not w or w["unit"] == "千克")
            check(not stock or stock["unit"] == "千克")
        unit = spot.get("unit", "CNY/g" if p.get("product") == "AU" else "CNY/kg" if silver else "")
        if p.get("product") == "AL":
            unit = "CNY/t"
        unit = {"CNY/t": "元 / 吨", "CNY/kg": "元 / 千克", "CNY/g": "元 / 克"}.get(unit, unit)
        add("期货收盘", fmt(f["close"], 2), f["ts_code"] + "  " + unit)
        add("上金所递延代理" if silver else "现货报价", fmt(spot.get("value"), 2), unit or "缺少同日现货")
        headline = "缺少可核对的同日价差。"
        if spot:
            basis = source("basis", True)
            leg = basis.get("legs", {}).get("anchor", {})
            gap = spot["value"] - f["close"]
            check(
                leg.get("contract") == f["ts_code"]
                and math.isclose(gap, leg["spot_minus_futures"], abs_tol=1e-7)
            )
            add(
                "递延价差" if silver else "基差",
                fmt(gap, 2),
                ("递延减期货，" if silver else "现货减期货，") + unit,
            )
            headline = (
                ("递延价较 " if silver else "现货较 ")
                + f["ts_code"]
                + (" 高 " if gap >= 0 else " 低 ")
                + fmt(abs(gap), 2)
                + " "
                + unit
                + "。"
            )
        if w:
            add("注册仓单", fmt(w["volume"], 0), w["unit"] + "，当日变化 " + fmt(w.get("change"), 0))
        if stock:
            check(day(stock["report_date"]) <= d)
            add(
                "交易所周库存",
                fmt(stock["stock"], 0),
                stock["unit"] + "，截至 " + date_str(stock["report_date"]),
            )
        if bal and bal.get("unit") == "kt_cu":
            add("全球精炼铜平衡", fmt(bal.get("refined_balance"), 1), bal["period"] + "，千吨，未季调")
        note = "现货与期货的报价时间可能不同。仓单和周库存存在交叠，不能相加。月度供需数据有发布时滞，负值表示短缺。"
        if p.get("product") == "AU":
            from .gold_report import FACTORS, FIT_NOTE, fit_rows, observations

            title = "沪金价格与宏观因子"
            note = FIT_NOTE
            rows.extend(observations(source, FACTORS))
            rows.extend(fit_rows(source("gold_fit")))
        if silver:
            title = "沪银与工业、贵金属代理"
            note = "递延合约不是即期现货。仓单不是周库存。固定月同日联动不等于实物需求。"
            fit = source("silver_fit").get("values")
            if fit:
                add("同月共同收益", str(fit["n"]) + " 组", "沪金、沪铜单独与联合解释度")
                add("联合解释度", f"{fit['both']:.2%}", f"沪金 {fit['au']:.2%} / 沪铜 {fit['cu']:.2%}")
        if p.get("product") == "AL":
            title = "沪铝与同月原料"
            note = "上海升贴水与长江参考基差不是同一指标。社会库存、交易所周库存和仓单不可相加。未取得真实电价和完全成本，不报实际利润。"
            for k, label, field in [
                ("al_inputs", "氧化铝期货", "ao_close"),
                ("al_social", "社会库存", "value"),
                ("al_export", "未锻轧铝及铝材出口", "value"),
            ]:
                x = source(k)
                if x:
                    when = date_str(x["period"])[:7] if k == "al_export" else date_str(x["period"])
                    add(
                        label,
                        fmt(x["values"][field], 2),
                        when + " · " + ("同月元/吨" if k == "al_inputs" else "吨"),
                    )
    elif mods == ["commodity", "options"]:
        title = "平值隐含波动率"
        label = "期权"
        check(p.get("iv_basis") == "both" and p.get("iv_version") and p.get("contract") == symbol)
        expiry = None
        values = []
        for key, cn in [("close", "收盘"), ("settle", "结算")]:
            row = source("archived_iv_" + key, True)
            check(
                row
                and row["leg_basis"] == key
                and row["source"] == "shfe_iv_history." + key
                and row["contract"] + ".SHF" == symbol
                and row["version"] == p["iv_version"]
                and row["usable_for_execution"] is False
            )
            term = row["expiry"], row["term_trading_days"]
            check(expiry in (None, term))
            expiry = term
            valid = (
                row["verified"] is True
                and not row["reason_codes"]
                and row["leg_count"] >= 2
                and term[1] > 0
                and row.get("atm_iv") is not None
                and row["atm_iv"] > 0
            )
            v = fmt(row["atm_iv"], 4, 100, "%") if valid else "未通过核验"
            values.append(v)
            if not valid:
                warnings.append(cn + "口径受限：" + ", ".join(row["reason_codes"] or ["UNVERIFIED"]))
            add(cn + "标的价", fmt(row.get("forward"), 2), "同月期货" + cn + "价")
            add(
                cn + " IV",
                v,
                f"成交量加权，{row['leg_count']} 条期权腿" if valid else "保留缺口，不跨口径替代",
            )
        add("剩余期限", str(term[1]) + " 个交易日", "到期日 " + date_str(term[0]))
        add("版本指纹", p["iv_version"][:16], "完整摘要见本地输入快照")
        headline = "收盘 IV：" + values[0] + "，结算 IV：" + values[1] + "。"
        note = "两套价格分别围绕同月期货价上下 3% 选取合约。按 252 个交易日年化，结算 IV 用于估值，不能充当收盘成交信号。"
    elif private:
        title = "组合集中度与重估"
        label = "私人账户"
        refs = p["sources"]
        v = data.get("valuation")
        pos = data["positions"]
        stamp = data["positions_asof"]
        check(
            stamp <= d
            and v
            and v["trade_date"] == d
            and pos
            and abs(math.fsum(float(i["market_value"]) for i in pos) - float(v["market_value"])) < 0.005,
            "portfolio total mismatch",
        )
        headline = "按 " + date_str(stamp) + " 的数量和 " + date_str(d) + " 的收盘价计算。"
        add("持仓快照日", date_str(stamp), "本地快照")
        add("证券数量", len(pos), "按持仓行计算")
        add("重估市值", fmt(v["market_value"]), "人民币元")
        add("第一大权重", fmt(v["top1_weight"], 2, 100, "%"), "分母为证券市值")
        add("前三大权重", fmt(v["top3_weight"], 2, 100, "%"), "分母为证券市值")
        add("集中度指数", fmt(v["hhi"], 4), "各证券权重平方和")
        note = "仅限本机。实际净资产及融资余额需要同日完整信用对账单。"
        if stamp != d:
            warnings.append("按旧持仓重估，不能视为当前实仓。")
        if data["credit_reconciliation"]["status"] != "RECONCILED":
            warnings.append("信用账户未完成对账。")
    else:
        raise ValueError("unsupported report module")
    check(refs, "no report sources")
    check(re.fullmatch(r"[A-Z0-9.]+", symbol))
    if any("未取得" in r for r in rows):
        warnings.append("部分字段缺失，详见表内标注。")
    if p["limits"] and not warnings:
        warnings.append("部分数据受限，原因码见本地快照。")
    return dict(
        title=title,
        label=label,
        symbol=symbol,
        headline=headline,
        rows=rows,
        note=note,
        warnings=warnings,
        task=p["task_id"],
        version=version,
        refs=refs,
        latest=max(x["known_at"] for x in refs),
    )


def compose(packets, private=False):
    check(packets and (not private or len(packets) == 1))
    check(len({(p["trade_date"], p["as_of"]) for p in packets}) == 1, "inconsistent cutoffs")
    check(len({(p["symbol"], tuple(p["modules"])) for p in packets}) == len(packets), "duplicate report item")
    d = packets[0]["trade_date"]
    cut = packets[0]["as_of"]
    check(day(d) <= clock(cut).strftime("%Y%m%d"))
    if any("review_record" in p for p in packets):
        from .review_report import sections_for

        check(not private and len(packets) == 1, "public standalone review required")
        sections = sections_for(packets[0])
    else:
        sections = [section(p, private) for p in packets]
    return dict(
        schema="research.report.v1",
        private=private,
        trade_date=d,
        as_of=cut,
        sections=sections,
        report_id=digest(encoded([d, cut, sections, private])),
    )


def source_lines(s):
    if s["label"] == "私人账户":
        return ["本机持仓快照与证券收盘价；逐证券依据保存在本机。"]
    return [r["source"] + "  ·  " + r["known_at"].replace("T", " ")[:19] for r in s["refs"]]


def markdown(model):
    text = [
        "# "
        + ("仅限本机｜组合研究" if model["private"] else "多资产研究")
        + "｜"
        + date_str(model["trade_date"]),
        "",
        "资料截止：" + model["as_of"],
        "报告指纹：" + model["report_id"],
        "本报告按截止时可见版本复核，不代表行情日盘中可得。",
    ]
    for s in model["sections"]:
        text += [
            "",
            "## " + s["symbol"] + " · " + s["title"],
            "",
            s["headline"],
            "",
            "| 指标 | 读数 | 口径 |",
            "|---|---:|---|",
        ] + ["| " + " | ".join(row) + " |" for row in s["rows"]]
        text += (
            [
                "",
                s["note"],
                *s["warnings"],
                *(["引用编号：" + "、".join(s["citations"])] if "citations" in s else []),
                "",
                "来源与可见时间（北京时间）：",
            ]
            + ["- " + v for v in source_lines(s)]
            + ["", "任务：" + s["task"], "输入版本：" + s["version"]]
        )
    return "\n".join(text) + "\n"


def save(model, packets, root, writer=None):
    check(compose(packets, model["private"]) == model)
    if writer is None:
        from .report_word import render as writer
    root = Path(root).resolve()
    check(
        not root.is_relative_to(Path(__file__).resolve().parents[2]),
        "choose an output folder outside repository",
    )
    root.mkdir(parents=True, exist_ok=True)
    prefix = (
        ("private_" if model["private"] else "market_")
        + dt.datetime.now(CST).strftime("%Y%m%d_%H%M%S_")
        + model["report_id"][:10]
        + "_"
    )
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=root))
    for name, obj in [("report.json", model), ("inputs.json", packets)]:
        (path / name).write_bytes(encoded(obj))
    (path / "report.md").write_bytes(markdown(model).encode("utf8"))
    writer(model, path / "report.docx")
    files = {p.name: digest(p.read_bytes()) for p in path.iterdir()}
    (path / "manifest.json").write_bytes(encoded(dict(report_id=model["report_id"], files=files)))
    verify(path)
    return path


def verify(path):
    path = Path(path)
    receipt = json.loads((path / "manifest.json").read_bytes())
    files = receipt["files"]
    check(set(files) == {"report.json", "report.md", "inputs.json", "report.docx"})
    for name, sha in files.items():
        check(digest((path / name).read_bytes()) == sha, "report artifact changed")
    m = json.loads((path / "report.json").read_bytes())
    inputs = json.loads((path / "inputs.json").read_bytes())
    check(
        m["report_id"] == receipt["report_id"]
        and compose(inputs, m["private"]) == m
        and markdown(m).encode() == (path / "report.md").read_bytes()
    )
    return m


def _archive(path, script):
    m = verify(path)
    check(not m["private"], "private reports stay local")
    rel = "Research_Notes/TradingAgents/Reports/" + path.name + ".md"
    cmd = [sys.executable, "-B", "-X", "utf8", str(script)]

    def call(*args):
        return subprocess.run(
            [*cmd, *args], capture_output=True, encoding="utf8", check=True, timeout=100
        ).stdout

    ack = json.loads(call("put", rel, "--from", str(path / "report.md")))
    check(
        ack["readback_identical"] is True and ack["uri"] == "viking://resources/obsidian/" + rel,
        "archive write mismatch",
    )
    check(call("get", rel).rstrip("\n") == markdown(m).rstrip("\n"), "archive readback mismatch")
    (path / "archive.json").write_bytes(encoded(ack))


def generate(
    items,
    trade_date,
    as_of,
    root,
    *,
    account=None,
    iv_archive=None,
    ov_script=None,
    review_ref=None,
    review_root=None,
    review_task=None,
    review_question=None,
):
    review_args = (review_root, review_ref, review_task, review_question)
    if any(x is not None for x in review_args) or any(i.startswith("review:") for i in items):
        check(
            len(items) == 1
            and re.fullmatch(r"review:(?:CU|AU|AG|AL)[0-9]{2}(?:0[1-9]|1[0-2])", items[0])
            and all(review_args)
            and account is None
            and iv_archive is None
            and ov_script is None,
            "public standalone review required",
        )
        from .review_report import load_review

        packets = [load_review(items[0].split(":")[1], trade_date, as_of, *review_args)]
        return save(compose(packets), packets, root)
    private = account is not None
    check(items and len(items) <= 12 and len(set(items)) == len(items))
    check(
        (private and items == ["portfolio"] and not ov_script and not iv_archive)
        or (not private and "portfolio" not in items),
        "private reports stay local",
    )
    check(clock(as_of) <= dt.datetime.now(CST), "future cutoff")
    packets = []
    for spec in items:
        if private:
            p = research("我的组合集中度", as_of, trade_date=trade_date, account=account)
        else:
            kind, code = spec.split(":")
            check(kind in ("equity", "etf", "commodity", "iv"))
            opts = {}
            check(re.fullmatch(r"[A-Za-z0-9.]+", code))
            if kind == "iv":
                check(iv_archive, "dedicated IV archive required")
                opts = dict(iv_mode="review", iv_basis="both", iv_archive=iv_archive)
            if kind == "commodity":
                check(
                    re.fullmatch(
                        r"CU|(?:AU|AG)(?:[0-9]{2}(?:0[1-9]|1[0-2]))?|AL[0-9]{2}(?:0[1-9]|1[0-2])",
                        code.upper(),
                    ),
                    "unsupported physical report",
                )
            p = research(
                {"equity": "财报与估值", "etf": "基金折溢价", "commodity": "供需与基差", "iv": "IV"}[kind],
                as_of,
                symbol=code,
                intent="options" if kind == "iv" else kind,
                trade_date=trade_date,
                **opts,
            )
            check(p["modules"] == (["commodity", "options"] if kind == "iv" else [kind]))
        packets.append(p)
    path = save(compose(packets, private), packets, root)
    if ov_script:
        _archive(path, ov_script)
    return path
