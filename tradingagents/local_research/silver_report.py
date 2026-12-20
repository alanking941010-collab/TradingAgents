"""Checked AG sections for the standard Word renderer; opinions cannot supply prices."""

import math

from .gold_report import LABELS
from .metal_specs import PROFILES
from .reporting import check, date_str
from .review_report import excerpt, volatility_rows


def fit_rows(v):
    n = v["n"]
    check(
        30 <= n <= 60 and v["first"] < v["split"] < v["last"] and v["first"] < v["drop"] <= v["last"],
        "silver dates",
    )
    result = []
    for key, label, count in [
        ("", "全窗", n),
        ("early_", "前段", n // 2),
        ("late_", "后段", n - n // 2),
        ("trim_", "剔除极值", n - 1),
    ]:
        au, cu, both = (v[key + k] for k in ("au", "cu", "both"))
        check(0 <= au <= both + 1e-10 and 0 <= cu <= both + 1e-10 and 0 <= both <= 1, "silver nested fits")
        result.append(
            [
                f"{label} · {count} 组",
                f"金 {au:.2%} / 铜 {cu:.2%}",
                f"联合 {both:.2%} · 加铜 {(both - au) * 100:+.2f} 个百分点",
            ]
        )
    result.extend(
        [
            ["控制铜后加金", f"{100 * (v['both'] - v['cu']):+.2f} 个百分点", "控制沪铜后新增的解释度"],
            ["联合调整后 R²", f"{1 - (1 - v['both']) * (n - 1) / (n - 3):.2%}", "含截距，两个价格因子"],
            [
                "联合回归系数",
                f"金 {v['beta_au']:+.3f} / 铜 {v['beta_cu']:+.3f}",
                "同日收益敏感度，非需求份额",
            ],
        ]
    )
    return result


def check_book(b, day):
    spec = PROFILES["AG"]
    lot = spec.multiplier
    check(b.get("kg_per_lot") == lot and b["lots_per_leg"] == 10 and b["strike"] > 0, "silver lot")
    dates = [b[f"day_{i}"] for i in range(6)]
    pos = [b[f"hedge_{i}"] for i in range(6)]
    check(
        dates == sorted(set(dates))
        and dates[-1] == int(day)
        and pos[-1] == 0
        and all(type(v) is int for v in pos),
        "silver path",
    )
    turn = sum(abs(x - y) for x, y in zip([0] + pos, pos))
    check(
        turn == b["turnover"]
        and b["option_per_side"] == spec.option_side
        and b["future_per_side"] == spec.future_side,
        "silver cost",
    )
    fees = 40 * spec.option_side + turn * spec.future_side
    option = hedge = 0
    for i in range(1, 6):
        a = 10 * lot * (b[f"premium_{i}"] - b[f"premium_{i - 1}"])
        f = pos[i - 1] * lot * (b[f"future_{i}"] - b[f"future_{i - 1}"])
        check(abs(a + f - b[f"gross_{i}"]) < 0.01, "silver daily cash")
        option += a
        hedge += f
    for k, v in dict(
        option=option,
        futures=hedge,
        fees=fees,
        buyer_net=option + hedge - fees,
        seller_net=-option - hedge - fees,
    ).items():
        check(abs(v - b[k]) < 0.01, "silver cash")
    return dates, pos


def sections(item, p, decision, opinions):
    from ..graph.review_quality_gate import facts

    sym = item["symbol"]
    scope = p["scope"]
    cards = p["cards"]
    joint = "options" in scope["modules"]
    pages = []

    def one(field):
        found = [
            c
            for c in cards.values()
            if c["field"] == field and c["scope"] == sym and c["use"] == "observation"
        ]
        check(len(found) <= 1, "duplicate silver observation")
        return found[0] if found else {}

    def value(k):
        return one(k).get("values", {})

    def page(title, headline, rows, note, fields=(), refs=()):
        cited = sorted(
            set(refs) | {k for k, c in cards.items() if c["scope"] == sym and c["field"] in fields}
        )
        check(cited and all(k in cards for k in cited), "missing silver citations")
        stamp = max(cards[k]["known_at"] for k in cited)
        pages.append(
            dict(
                symbol=sym,
                label="沪银联合评审" if joint else "沪银双属性评审",
                title=title,
                headline=headline,
                rows=rows,
                note=note,
                warnings=[],
                task=p["task_id"],
                version=item["review_ref"],
                refs=[dict(source="公开证据包 " + p["packet_id"][:16], known_at=stamp)],
                latest=stamp,
                citations=cited,
            )
        )

    f = value("future")
    spot = value("spot").get("value")
    w = value("warrants")
    stock = value("weekly_stock")
    rows = [[sym[:6] + " · 期货收盘", f"{f['close']:,.0f} 元/千克", f"结算 {f['settle']:,.0f} 元/千克"]]
    if spot and value("basis"):
        gap = spot - f["close"]
        check(
            math.isclose(gap, value("basis")["legs.anchor.spot_minus_futures"], abs_tol=1e-7), "silver basis"
        )
        rows.append(["上金所 Ag(T+D)", f"{spot:,.0f} 元/千克", f"递延减期货收盘 {gap:+,.0f} 元/千克"])
    else:
        rows.append(["递延与价差", "未核验", "不跨日补值"])
    rows.append(
        ["注册仓单", f"{w['volume']:,.0f} 千克", f"较前日 {w['change']:+,.0f} 千克"]
        if w
        else ["注册仓单", "未核验", "只用同日数据"]
    )
    rows.append(
        ["交易所周库存", f"{stock['stock']:,.0f} 千克", date_str(one("weekly_stock")["period"])]
        if "stock" in stock
        else ["交易所周库存", "未核验", "仓单不替代库存，缺值不当零"]
    )
    for field, name, key, suffix in [
        ("silver_lbma", "伦敦银定盘", "usd_per_oz", "美元/盎司"),
        ("silver_slv", "SLV 持银", "tonnes", "吨"),
        ("silver_pmi", "中国制造业 PMI", "index", "点"),
    ]:
        card = one(field)
        if card:
            when = date_str(card["period"])
            rows.append([name, f"{card['values'][key]:,.2f} {suffix}", when[:7] if key == "index" else when])
        else:
            rows.append([name, "缺少数据", "未使用其他序列替代"])
    gaps = "指定月席位未核验。" if "DATED_SEAT_PROXY_UNAVAILABLE" in p["limits"] else ""
    page(
        "沪银价格与实物证据",
        f"{sym[:6]} 固定交割月。评审裁决：{LABELS[decision['final_trade_decision']]}。仅供事后复盘。",
        rows,
        "上金所递延合约不是即期现货，伦敦定盘与国内收盘不同步。基金持银量只反映单日存量。\n制造业景气不能替代光伏、电子等行业用银量；仓单变化不足以证明工业需求变化。"
        + gaps,
        ["future", "basis", "spot", "warrants", "weekly_stock", "silver_lbma", "silver_slv", "silver_pmi"],
    )
    v = value("silver_fit")
    check(v and v["last"] == int(scope["day"]), "silver fit missing")
    page(
        "沪金与沪铜分别解释了多少？",
        f"{date_str(str(v['first']))} 至 {date_str(str(v['last']))}。按相同交割月和交易日比较银价收益。",
        fit_rows(v),
        f"前四行是样本内 R²。加铜指联合减仅沪金。使用连续交易日收盘对数收益，前段截至 {date_str(str(v['split']))}。\n极值检验只删去 {date_str(str(v['drop']))} 的最大绝对银收益。铜价也受美元与共同风险偏好影响，不能将增量归给工业需求，更不能当成预测能力。",
        ["silver_fit"],
    )
    if joint:
        matches = decision.get("verified_volatility", [])
        check(
            value("month_iv") and any(x["symbol"] == sym and x["iv_basis"] == "close" for x in matches),
            "silver IV anchor",
        )
        rows = volatility_rows(p, decision)
        refs = {k for x in matches for k in x["refs"]}
        curve = sorted(
            (c["scope"][:6], c["values"]["close"]) for k, c in cards.items() if c["field"] == "curve"
        )
        note = "各月收盘（元/千克）：" + "，".join(f"{k} {v:,.0f}" for k, v in curve) + "。"
        missing = [k for k, _ in curve if not any(x["symbol"][:6] == k for x in matches)]
        if missing:
            note += "、".join(missing) + " 缺合格配对，不以邻月替代。"
        refs.update(k for k, c in cards.items() if c["field"] == "curve")
        h = facts(scope, cards).get("hf_rv")
        if h:
            for k, c in sorted(cards.items(), key=lambda x: x[1]["values"].get("minutes", 0)):
                x = c["values"]
                if (
                    c["field"] == "hf_rv"
                    and c["scope"] == sym
                    and all(x[t] == h[t] for t in ("observations", "start", "end"))
                    and x["annualization"] == 252
                ):
                    refs.add(k)
                    note += f"\n{x['minutes']} 分钟同窗总 RV {x['value']:.2%}，连续 {x['continuous']:.2%}；收盘 IV 减总 RV 为 {100 * (value('month_iv')['atm_iv'] - x['value']):+.2f} 点。"
        else:
            note += " 同窗分钟波动未核验。"
        note += "\n表内两套 IV 均减历史收盘 RV，先算后取整。年化 252 日；Black-76 利率 1.5%，未计提前行权。"
        page(
            "分月隐波与实现波动",
            "价差只描述历史比较。分钟总波动包含跳空，日内对冲未必能覆盖。",
            rows,
            note,
            refs=refs,
        )
        rows = []
        dates = None
        strike = None
        for key, label in [("straddle_close", "收盘"), ("straddle_settle", "结算")]:
            b = value(key)
            if not b:
                rows.append([label, "未核验", "同月跨式路径不完整"])
                continue
            dates_now, pos = check_book(b, scope["day"])
            check(dates is None or (dates_now == dates and strike == b["strike"]), "different silver paths")
            dates = dates_now
            strike = b["strike"]
            rows.extend(
                [
                    [
                        label + " · 买方净额",
                        f"{b['buyer_net']:+,.2f} 元",
                        f"卖方净额 {b['seller_net']:+,.2f} 元",
                    ],
                    ["买方期权损益", f"{b['option']:+,.2f} 元", f"期货对冲 {b['futures']:+,.2f} 元"],
                    ["期货换手", f"{b['turnover']} 手", f"示例总成本 {b['fees']:,.2f} 元"],
                    ["逐日期货手数", "、".join(map(str, pos)), "负数为空头，末日清零"],
                ]
            )
        times = "、".join(date_str(str(d))[5:] for d in dates) if dates else "缺少路径"
        spec = PROFILES["AG"]
        page(
            "跨式与逐日 Delta 对冲",
            f"{sym[:6]} 行权价 {strike:g}，每腿 10 手，每手 15 千克。" if strike else "未取得合格标记。",
            rows,
            f"标记日：{times}。入场选收盘附近平值且双腿有成交的执行价，开仓即对冲，此后每日收盘调整至最近整数手。\n结算路径独立重算。期权与期货单边示例成本分别为每手 {spec.option_side:g}、{spec.future_side:g} 元。无同步盘口，非可成交回测。",
            ["future", "straddle_close", "straddle_settle"],
        )
    selected = [
        ("Bull Researcher", "多方"),
        ("Bear Researcher", "空方"),
        ("Research Manager", "研究经理"),
        ("Trader", "交易员"),
        ("Conservative Analyst", "保守风控"),
        ("Portfolio Manager", "投资经理"),
    ]
    rows = []
    refs = set()
    for role, label in selected:
        op = opinions[role]
        refs.update(op["supports"])
        s = excerpt(op["reason"])
        quote = s.split("。")[0] + "。" if s else "复核条件：" + op["falsifier"]
        rows.append([label, LABELS[op["stance"]], quote])
    page(
        "角色分歧与复核条件",
        "下表节选角色原文，含程序要求引用的观察句。角色立场不等同于最终裁决。",
        rows,
        "研究经理反证｜"
        + opinions["Research Manager"]["falsifier"]
        + "\n投资经理反证｜"
        + opinions["Portfolio Manager"]["falsifier"],
        refs=refs,
    )
    return pages
