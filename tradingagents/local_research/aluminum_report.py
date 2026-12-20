"""Checked AL sections for the standard Word renderer; opinions cannot supply prices."""

import math

from .aluminum_chain import ANODE_USE, AO_USE, KWH, margin_scenarios
from .gold_report import LABELS
from .metal_specs import PROFILES
from .reporting import check, date_str
from .review_report import excerpt, volatility_rows


def check_book(b, day):
    spec = PROFILES["AL"]
    lot = spec.multiplier
    check(b.get("tonnes_per_lot") == lot and b["lots_per_leg"] == 10 and b["strike"] > 0, "aluminum lot")
    dates = [b[f"day_{i}"] for i in range(6)]
    pos = [b[f"hedge_{i}"] for i in range(6)]
    check(
        dates == sorted(set(dates))
        and dates[-1] == int(day)
        and pos[-1] == 0
        and all(type(v) is int for v in pos),
        "aluminum path",
    )
    turn = sum(abs(x - y) for x, y in zip([0] + pos, pos))
    check(
        turn == b["turnover"]
        and b["option_per_side"] == spec.option_side
        and b["future_per_side"] == spec.future_side,
        "aluminum cost",
    )
    fees = 40 * spec.option_side + turn * spec.future_side
    option = hedge = 0
    for i in range(1, 6):
        a = 10 * lot * (b[f"premium_{i}"] - b[f"premium_{i - 1}"])
        f = pos[i - 1] * lot * (b[f"future_{i}"] - b[f"future_{i - 1}"])
        check(abs(a + f - b[f"gross_{i}"]) < 0.01, "aluminum daily cash")
        option += a
        hedge += f
    for k, v in dict(
        option=option,
        futures=hedge,
        fees=fees,
        buyer_net=option + hedge - fees,
        seller_net=-option - hedge - fees,
    ).items():
        check(abs(v - b[k]) < 0.01, "aluminum cash")
    return dates, pos


def distinct_quote(op, used):
    for clause in excerpt(op["reason"]).split("。"):
        if clause and clause + "。" not in used:
            return clause + "。"
    return "复核条件：" + op["falsifier"]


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
        check(len(found) <= 1, "duplicate aluminum observation")
        return found[0] if found else {}

    def value(k):
        return one(k).get("values", {})

    def page(title, headline, rows, note, fields=(), refs=()):
        cited = sorted(
            set(refs) | {k for k, c in cards.items() if c["scope"] == sym and c["field"] in fields}
        )
        check(cited and all(k in cards for k in cited), "missing aluminum citations")
        stamp = max(cards[k]["known_at"] for k in cited)
        pages.append(
            dict(
                symbol=sym,
                label="沪铝联合评审" if joint else "沪铝产业链评审",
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
    check(f and one("future")["period"] == scope["day"], "aluminum anchor")

    def date(k):
        return date_str(one(k)["period"])

    def change(k, key="change"):
        x = value(k)
        if key not in x:
            return "未核验前值"
        before = x.get("previous_day", x.get("prior_day"))
        when = date_str(str(before))[5:] if before else "前日"
        return f"较{when} {x[key]:+,.0f}"

    spot = value("spot").get("value")
    premium = value("al_premium").get("value")
    rows = [[sym[:6] + " 期货收盘", f"{f['close']:,.0f} 元/吨", f"结算 {f['settle']:,.0f} 元/吨"]]
    if spot is not None and value("basis"):
        gap = spot - f["close"]
        check(
            math.isclose(gap, value("basis")["legs.anchor.spot_minus_futures"], abs_tol=1e-7),
            "aluminum basis",
        )
        rows.append(["长江现货均价", f"{spot:,.0f} 元/吨", f"减期货收盘 {gap:+,.0f} 元/吨"])
    else:
        rows.append(["长江参考基差", "未核验", "不跨日补价"])
    rows.append(
        [
            "上海铝升贴水",
            f"{premium:+,.0f} 元/吨" if premium is not None else "未核验",
            "与长江参考基差分开列示",
        ]
    )
    for key, label, col, chg in [
        ("warrants", "注册仓单", "volume", "change"),
        ("al_social", "社会库存", "value", "change"),
        ("weekly_stock", "上期所周库存", "stock", "computed_change"),
    ]:
        val = value(key)
        rows.append(
            [label, f"{val[col]:,.0f} 吨", date(key) + " · " + change(key, chg)]
            if col in val
            else [label, "未核验", "不以其他库存替代"]
        )
    w, so = value("warrants"), value("al_social")
    note = "库存变动单位为吨。仓单、社库、交易所周库存覆盖范围有交叠，日期也可能不同，不相加、不抵销。"
    if w and so and so.get("change", 0) * w["change"] < 0:
        note += "仓单与社库最近两次变化方向相反，不能据此断言全市场去库。"
    if "DATED_SEAT_PROXY_UNAVAILABLE" in p["limits"]:
        note += "指定月席位缺证。"
    page(
        "现货价格与三种库存",
        f"{sym[:6]} 固定交割月 · 最终裁决：{LABELS[decision['final_trade_decision']]}。长江报价与期货收盘未必同步。",
        rows,
        note,
        ["future", "spot", "basis", "al_premium", "warrants", "al_social", "weekly_stock"],
    )
    pair = value("al_inputs")
    check(
        pair
        and pair["delivery"] == int(sym[2:6])
        and pair["al_close"] == f["close"]
        and date("al_inputs") == date("future"),
        "aluminum raw material mismatch",
    )
    ao = pair["ao_close"]
    al = f["close"]
    cost = ao * AO_USE
    rows = [
        ["原料价格代理", f"AO{sym[2:6]} · {ao:,.0f} 元/吨", "同交割月收盘，非采购发票"],
        ["氧化铝折合成本", f"{cost:,.2f} 元/吨铝", f"假设每吨铝耗用 {AO_USE:g} 吨氧化铝"],
        ["扣原料后余额", f"{al - cost:,.2f} 元/吨铝", "尚未扣电力、阳极及其他成本"],
    ]
    for fen, res in margin_scenarios(al, ao).items():
        rows.append(
            [
                f"假设电价 {fen / 100:.2f} 元/度",
                f"电费 {fen * KWH / 100:,.0f} 元/吨",
                f"扣两项后余 {res:,.2f} 元/吨铝",
            ]
        )
    rows.extend(
        [
            ["电价每升 1 分/度", f"余额减少 {KWH / 100:g} 元/吨", f"假设电耗 {KWH:,} 度/吨铝"],
            [
                "原料每涨 100 元/吨",
                f"氧化铝影响 −{AO_USE * 100:g} 元/吨",
                f"阳极另计，每涨百元影响 −{ANODE_USE * 100:g} 元/吨",
            ],
        ]
    )
    page(
        "冶炼成本敏感性｜非实际利润",
        "同月期货价作参照。以下是假设电价，不是铝厂实际购电价格。",
        rows,
        "余额＝铝收盘价－氧化铝收盘价×1.93－电价×13,500。尚未扣除预焙阳极、人工、运费、折旧等，也未统一税费和采购周期。不能据此判断实际盈亏。\n单耗参考：中国银河证券《电解铝行业深度报告》2023-09-21，第 20 页，阳极按 0.45 吨/吨铝。",
        ["future", "al_inputs"],
    )
    rows = []
    ex = value("al_export")
    pmi = value("al_pmi")
    prod = value("al_output")
    if ex:
        rows.append(
            ["未锻轧铝及铝材出口", f"{ex['value']:,.1f} 吨", date("al_export")[:7] + " · 海外需求线索"]
        )
        if ex.get("previous", 0) > 0:
            rows.append(
                ["上月出口", f"{ex['previous']:,.1f} 吨", f"本月环比 {ex['change'] / ex['previous']:+.2%}"]
            )
    else:
        rows.append(["出口量", "未核验", "不推断外需变化"])
    rows.append(
        ["制造业 PMI", f"{pmi['value']:.1f}", date("al_pmi")[:7] + " · 全国景气，非铝订单"]
        if pmi
        else ["制造业 PMI", "未核验", "不填前值"]
    )
    if prod:
        suffix = " · 历史值" if prod["age_days"] > 120 else " · 估算"
        rows.append(["中国原铝产量估计", f"{prod['kt']:,.0f} 千吨", date("al_output")[:7] + suffix])
    rows.extend(
        [
            ["建筑与交通", "无直接订单数据", "需核实型材开工及汽车用铝"],
            ["国内终端用铝", "未核验", "不能由出口或库存倒推出消费"],
        ]
    )
    page(
        "出口与国内需求分开看",
        "库存和价格能提供交叉验证，无法独立确认需求强弱。",
        rows,
        "出口量含未锻轧铝和铝材，不等于原铝净出口。PMI 为月度制造业指标；历史产量不能代替当期产出。\n若要验证需求回升，需补充铝材企业订单、开工率与分行业出货；若要验证利润，需取得同期到厂原料价与电费单。",
        ["future", "al_export", "al_output", "al_pmi", "al_social"],
    )
    if joint:
        matches = decision.get("verified_volatility", [])
        check(
            value("month_iv") and any(x["symbol"] == sym and x["iv_basis"] == "close" for x in matches),
            "aluminum IV anchor",
        )
        rows = volatility_rows(p, decision)
        refs = {k for x in matches for k in x["refs"]}
        curve = sorted(
            (c["scope"][:6], c["values"]["close"]) for k, c in cards.items() if c["field"] == "curve"
        )
        note = "各月收盘（元/吨）：" + "，".join(f"{k} {v:,.0f}" for k, v in curve) + "。"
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
        spreads = [x["iv_minus_rv_points"] for x in matches if x["symbol"] == sym]
        summary = "价差只描述历史比较。分钟总波动包含跳空，日内对冲未必能覆盖。"
        if min(spreads) < 0 < max(spreads):
            summary = f"{sym[:6]} 两种隐波与同一日频 RV 的差值符号相反。单一口径不足以认定错价。"
        page(
            "分月隐波与实现波动",
            summary,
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
            check(dates is None or (dates_now == dates and strike == b["strike"]), "different aluminum paths")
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
        spec = PROFILES["AL"]
        page(
            "跨式与逐日 Delta 对冲",
            f"{sym[:6]} 行权价 {strike:,.0f} 元/吨，每腿 10 手，每手 5 吨。"
            if strike
            else "未取得合格标记。",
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
        quote = distinct_quote(op, {r[2] for r in rows})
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
