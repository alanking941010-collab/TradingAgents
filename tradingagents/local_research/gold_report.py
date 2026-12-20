"""Gold projections for the public renderer. Tables come from observations, never model numbers."""

import math
import re
from collections import Counter

from .metal_specs import PROFILES
from .reporting import check, date_str

LABELS = {"POSITIVE": "偏多", "NEGATIVE": "偏空", "WATCH": "观察", "ABSTAIN": "弃权", "NO_SIGNAL": "无信号"}
FACTORS = [
    ("gold_DFII10", "美国实际利率", "real_yield_pct", "%", 2),
    ("gold_DTWEXBGS", "广义美元", "broad_usd_index", "", 2),
    ("gold_DEXCHUS", "美元兑人民币", "cny_per_usd", "", 4),
    ("gold_VIXCLS", "VIX", "vix_points", "", 2),
]
WORLD = [
    ("gold_lbma", "伦敦金 PM 定盘", "usd_per_oz", "美元/盎司", 2),
    ("gold_comex", "COMEX 同月结算", "usd_per_oz", "美元/盎司", 2),
    ("gold_gld", "GLD 持金量", "holdings_tonnes", "吨", 2),
    ("gold_cot", "COT 非商业净仓", "net_lots", "手", 0),
]


def observations(source, items):
    rows = []
    for key, label, col, unit, dec in items:
        c = source(key)
        if not c:
            rows.append([label, "未取得", "截至研究时点无合格数据"])
            continue
        v = c["values"]
        note = date_str(c["period"])
        if "r2" in v:
            note += f" · n={v['n']}，R² {v['r2']:.2%}"
        if "delivery_yyyymm" in v:
            note += f" · {v['delivery_yyyymm']} 月合约"
        rows.append([label, f"{v[col]:,.{dec}f} {unit}".strip(), note])
    return rows


def fit_rows(c):
    if not c:
        return [["四因子拟合", "未取得", "不填补缺失日期或退化样本"]]
    v = c["values"]
    check(v["last"] == int(c["period"]) and 20 <= v["n"] <= 60 and v["first"] <= v["last"], "gold fit window")
    rows = [
        ["共同收益样本", f"{v['n']} 组", date_str(str(v["first"])) + " 至 " + date_str(str(v["last"]))],
        ["实际利率与美元", f"R² {v['real_usd_r2']:.2%}", "同日配对，不含汇率与 VIX"],
    ]
    for key, label in [("same", "四因子 · 同日"), ("prior", "四因子 · 错时")]:
        r = v[key + "_r2"]
        adj = v[key + "_adj"]
        check(
            0 <= r <= 1 and math.isclose(adj, 1 - (1 - r) * (v["n"] - 1) / (v["n"] - 5), abs_tol=1e-9),
            "gold fit identity",
        )
        rows.append([label, f"R² {r:.2%}", f"调整后 R² {adj:.2%}"])
    return rows


FIT_NOTE = "两种配对使用相同的沪金相邻收盘收益。错时配对在区间两端各取严格早于该日的最近共同观察日。中美收盘不同步，入库时间不等于首发时间。结果只描述样本内关联，不能把未解释部分归为避险需求。"


def validate_book(v, day):
    spec = PROFILES["AU"]
    check(v["grams_per_lot"] == spec.multiplier and v["lots_per_leg"] == 10 and v["strike"] > 0, "gold lot")
    hs = [v[f"hedge_{i}"] for i in range(6)]
    days = [v[f"day_{i}"] for i in range(6)]
    check(
        all(type(h) is int for h in hs)
        and hs[-1] == 0
        and days == sorted(set(days))
        and days[-1] == int(day),
        "hedge path",
    )
    turn = sum(abs(a - b) for a, b in zip([0] + hs, hs))
    check(
        turn == v["turnover"]
        and v["option_per_side"] == spec.option_side
        and v["future_per_side"] == spec.future_side,
        "cost profile",
    )
    fees = 40 * spec.option_side + turn * spec.future_side
    opt = hedge = 0
    for i in range(1, 6):
        a = 10000 * (v[f"premium_{i}"] - v[f"premium_{i - 1}"])
        b = spec.multiplier * hs[i - 1] * (v[f"future_{i}"] - v[f"future_{i - 1}"])
        check(abs(a + b - v[f"gross_{i}"]) < 0.01, "daily hedge cash")
        opt += a
        hedge += b
    for k, amount in [
        ("fees", fees),
        ("option", opt),
        ("futures", hedge),
        ("buyer_net", opt + hedge - fees),
        ("seller_net", -opt - hedge - fees),
    ]:
        check(abs(v[k] - amount) < 0.01, "hedge cash")
    return opt + hedge - fees, -opt - hedge - fees


def sections(item, p, decision, opinions):
    from ..graph.review_quality_gate import facts

    sym = item["symbol"]
    cards = p["cards"]
    scope = p["scope"]
    pages = []

    def one(name):
        hits = [
            c
            for c in cards.values()
            if c["field"] == name and c["scope"] == sym and c["use"] == "observation"
        ]
        check(len(hits) <= 1, "duplicate gold fact")
        return hits[0] if hits else None

    def value(name):
        return (one(name) or {}).get("values", {})

    def page(title, headline, rows, note, fields=(), roles=(), refs=()):
        citations = sorted(
            set(refs)
            | {k for k, c in cards.items() if c["scope"] == sym and c["field"] in fields}
            | {k for r in roles for k in opinions[r]["supports"]}
        )
        if not citations:
            citations = [k for k, c in cards.items() if c["field"] == "future" and c["scope"] == sym]
        check(citations and all(k in cards for k in citations), "gold citations")
        stamp = max(cards[k]["known_at"] for k in citations)
        pages.append(
            dict(
                symbol=sym,
                label="沪金联合评审" if "options" in scope["modules"] else "沪金宏观评审",
                title=title,
                headline=headline,
                rows=rows,
                note=note,
                warnings=[],
                task=p["task_id"],
                version=item["review_ref"],
                refs=[dict(source="公开证据包 " + p["packet_id"][:16], known_at=stamp)],
                latest=stamp,
                citations=citations,
            )
        )

    def quote(role, field="reason"):
        raw = re.sub(r"E[0-9a-f]{10}", "", opinions[role][field])
        # Keep complete clauses and their negations. Contract identifiers are not amounts.
        for sentence in re.split(r"[。；;]", raw):
            sentence = sentence.strip()
            plain = re.sub(r"AU[0-9]{4}(?:\.SHF)?", "", sentence)
            if 5 <= len(sentence) <= 68 and not re.search(
                r"\d|_|本文|本卡|本角色|^但|^且|^仅为历史标记$", plain
            ):
                return sentence + "。"
        if field == "reason":
            return "反证：" + quote(role, "falsifier")
        return "详见原始评审记录。"

    counts = Counter(x["stance"] for x in opinions.values())
    votes = "、".join(LABELS[k] + str(n) for k, n in sorted(counts.items()))
    close = value("future")["close"]
    spot = value("spot").get("value")
    w = value("warrants")
    physical = [[sym[:6] + " 收盘", f"{close:,.2f} 元/克", "固定月，不拼接主力价格"]]
    if spot is not None and value("basis"):
        gap = spot - close
        check(abs(gap - value("basis")["legs.anchor.spot_minus_futures"]) < 1e-7)
        physical.append(["上金所 Au99.99", f"{spot:,.2f} 元/克", f"现货减期货 {gap:+.2f} 元/克"])
    else:
        physical.append(["现货与基差", "未取得", "不使用异日替代"])
    physical.append(
        ["上期所黄金仓单", f"{w['volume']:,.0f} 千克", f"较前日 {w['change']:+,.0f} 千克"]
        if w
        else ["黄金仓单", "未取得", "未核验同日余额"]
    )
    physical += observations(one, WORLD)
    gaps = [
        desc
        for key, desc in [
            ("MISSING:weekly_stock", "周库存"),
            ("DATED_SEAT_PROXY_UNAVAILABLE", "指定月席位"),
            ("OBSERVED_PHYSICAL_BALANCE_UNAVAILABLE", "实物供需平衡"),
        ]
        if key in p["limits"]
    ]
    page(
        "沪金价格与跨市场证据",
        f"研究裁决：{LABELS[decision['final_trade_decision']]}。角色立场：{votes}。仅供复盘。",
        physical,
        "程序核对｜人民币现货和期货、伦敦定盘与纽约期货结算不是同步报价。GLD 和非商业净仓只是背景。仓单不是周库存。"
        + ((" 本次缺少：" + "、".join(gaps) + "。") if gaps else "")
        + "\n投资经理观点摘录｜"
        + quote("Portfolio Manager"),
        ["future", "spot", "basis", "warrants"] + [x[0] for x in WORLD],
        ["Portfolio Manager"],
    )
    page(
        "宏观因子与时间配对",
        "分开看观察日与资料可见时间。各单因子样本不同，解释度不能相加。",
        observations(one, FACTORS) + fit_rows(one("gold_fit")),
        FIT_NOTE + "\n研究经理观点摘录｜" + quote("Research Manager"),
        ["gold_fit"] + [x[0] for x in FACTORS],
        ["Research Manager"],
    )
    if "options" in scope["modules"]:
        pairs = {(x["symbol"], x["iv_basis"]): x for x in decision["verified_volatility"]}
        check((sym, "close") in pairs and one("month_iv"), "no verified gold anchor")
        curve = sorted((c["scope"], c["values"]["close"]) for c in cards.values() if c["field"] == "curve")
        rows = []
        refs = [k for k, c in cards.items() if c["field"] == "curve"]
        for code, px in curve:
            for b, name in [("close", "收盘"), ("settle", "结算")]:
                fact = pairs.get((code, b))
                label = code[:6] + " · " + name
                if fact is None:
                    rows.append([label, "未核验", "缺同月配对，不替补"])
                    continue
                refs.extend(fact["refs"])
                iv = fact["iv_pct"]
                rv = fact["rv_close_pct"]
                gap = fact["iv_minus_rv_points"]
                rows.append(
                    [label, f"IV {iv:.2f}%", f"{fact['observations']} 日 RV {rv:.2f}% · 差 {gap:+.2f} 点"]
                )
        hf = facts(scope, cards).get("hf_rv")
        note = "各月期货收盘（元/克）：" + "，".join(f"{name[:6]} {px:.2f}" for name, px in curve) + "。"
        if hf:
            refs.append(hf["ref"])
            x = cards[hf["ref"]]["values"]
            diff = 100 * (value("month_iv")["atm_iv"] - x["value"])
            note += f"\n{sym[:6]} 同窗 {hf['observations']} 日、{hf['minutes']} 分钟总 RV {hf['total_pct']}%，连续 RV {hf['continuous_pct']}%。收盘 IV 减总 RV 为 {diff:+.2f} 点，日内对冲难以覆盖跳空。"
        else:
            note += " 同窗高频 RV 未核验。"
        note += "\n按交易日年化，表内两种 IV 均减同月历史收盘 RV，差值先计算再四舍五入。美式期权采用 Black-76 比较，利率 1.5%，不含提前行权溢价。"
        page("分月定价与实现波动", "同月、同价源反解；价差不代表可成交优势。", rows, note, refs=refs)
        marks = [value("straddle_" + b) for b in ("close", "settle")]
        rows = []
        if all(marks):
            check(
                all(marks[0][k] == marks[1][k] for k in ["strike", *[f"day_{i}" for i in range(6)]]),
                "incompatible paths",
            )
        for name, v in zip(("收盘", "结算"), marks):
            if not v:
                rows.append([name, "未核验", "逐日路径不完整"])
                continue
            buy, sell = validate_book(v, scope["day"])
            rows.extend(
                [
                    [name + " · 买方净额", f"{buy:+,.0f} 元", f"卖方净额 {sell:+,.0f} 元"],
                    ["期权损益", f"{v['option']:+,.0f} 元", f"期货对冲 {v['futures']:+,.0f} 元"],
                    ["期货换手与成本", f"{v['turnover']} 手", f"总示例成本 {v['fees']:,.0f} 元"],
                    [
                        "逐日期货手数",
                        "、".join(str(v[f"hedge_{i}"]) for i in range(6)),
                        "按下方日期排序，负数为空头",
                    ],
                ]
            )
        v = next((x for x in marks if x), None)
        spec = PROFILES["AU"]
        label = (
            f"{sym[:6]} 固定行权价 {v['strike']:g}，每腿 10 手，每手 1,000 克。"
            if v
            else "缺合格同月对冲路径。"
        )
        dates = "、".join(date_str(str(v[f"day_{i}"]))[5:] for i in range(6)) if v else "不可用"
        page(
            "跨式与逐日 Delta 对冲",
            label,
            rows,
            f"标记日（月日）：{dates}。开仓即算 Delta，期货按最近整数手调整，退出清零。收盘为主路径；结算另算 Delta 和仓位，不是同笔交易换个估值。"
            f"\n期权、期货每手单边示例成本为 {spec.option_side:g}、{spec.future_side:g} 元。未核验同步盘口，历史标记不代表成交。",
            ["straddle_close", "straddle_settle"],
        )
    roles = [
        "Bull Researcher",
        "Bear Researcher",
        "Trader",
        "Aggressive Analyst",
        "Conservative Analyst",
        "Neutral Analyst",
    ]
    names = ["多方", "空方", "交易员", "进取风控", "保守风控", "中性风控"]
    rows = [[n, LABELS[opinions[r]["stance"]], quote(r)] for r, n in zip(roles, names)]
    page(
        "多空分歧与复核条件",
        "下表为模型观点摘录，不是新增事实。具体引用和完整发言保存在评审底稿。",
        rows,
        "投资经理反证摘录｜"
        + quote("Portfolio Manager", "falsifier")
        + "\n研究经理反证摘录｜"
        + quote("Research Manager", "falsifier")
        + "\n评审完成不表示允许交易，本次不输出订单。",
        roles=roles + ["Research Manager", "Portfolio Manager"],
    )
    return pages
