"""Rebuild a public review from its checked evidence; no model or account access."""

import re
from collections import Counter

from . import evidence, feedback
from .identity import digest, encoded
from .reporting import check


def load_review(symbol, day, cut, root, key, task, question):
    rec = feedback.read(root, "decision", key)
    expected = evidence.public_request(
        question, cut, trade_date=day, symbol=symbol, task=task, iv_mode="review"
    )
    check(
        rec["status"] == "REVIEWED" and rec["task_id"] == expected["task_id"], "wrong review task or status"
    )
    current = evidence.prepare(question, cut, trade_date=day, symbol=symbol, task=task, iv_mode="review")
    check(current == rec["packet"], "review evidence changed")
    return dict(
        symbol=expected["symbol"],
        modules=expected["modules"],
        trade_date=day,
        as_of=cut,
        task_id=expected["task_id"],
        review_ref=key,
        review_record=rec,
    )


def verify_record(item):
    from ..graph import evidence_graph as eg
    from ..graph.review_context import role_cards

    rec = item["review_record"]
    p = rec["packet"]
    scope = p["scope"]
    turns = rec["turns"]
    d = rec["decision"]
    check(
        rec["kind"] == "decision"
        and rec["status"] == "REVIEWED"
        and digest(encoded(rec)) == item["review_ref"],
        "review changed",
    )
    check(
        item["task_id"] == rec["task_id"] == p["task_id"]
        and item["modules"] == scope["modules"]
        and (
            scope["modules"] == ["commodity", "options"]
            or (item["symbol"].startswith(("AU", "AG", "AL")) and scope["modules"] == ["commodity"])
        )
        and not scope.get("relation")
        and scope["symbols"] == [item["symbol"]]
        and re.fullmatch(r"(?:CU|AU|AG|AL)\d{2}(?:0[1-9]|1[0-2])\.SHF", item["symbol"])
        and scope["day"] == item["trade_date"]
        and scope["as_of"] == item["as_of"]
        and scope["mode"] == "retrospective",
        "review scope",
    )
    check(
        p["packet_id"] == evidence.checksum({k: v for k, v in p.items() if k != "packet_id"}),
        "review packet changed",
    )
    check(
        all(
            c["known_at"] <= scope["as_of"] and key == "E" + evidence.checksum([scope, c])[:10]
            for key, c in p["cards"].items()
        ),
        "unverified review observation",
    )
    order = [t["role"] for t in turns]
    check(
        len(order) == len(eg.ROLES) and set(order) == set(eg.ROLES) and order[4:] == list(eg.ROLES)[4:],
        "incomplete review",
    )
    check(
        [a["role"] for a in rec["attempts"] if a["result"] == "ok"] == order
        and all(
            a["packet_id"] == p["packet_id"] and a["visible_refs"] == sorted(role_cards(p, a["role"]))
            for a in rec["attempts"]
        ),
        "review trace changed",
    )
    check(d["execution_allowed"] is False and "RETROSPECTIVE_ONLY" in d["blockers"], "execution boundary")
    replay = eg.decide(p, turns)

    def normalize(d):
        if "verified_volatility" not in d:
            return d
        facts = [dict(x, refs=sorted(x["refs"])) for x in d["verified_volatility"]]
        return dict(d, verified_volatility=sorted(facts, key=lambda x: (x["symbol"], x["iv_basis"])))

    check(normalize(replay) == normalize(d), "review replay mismatch")
    return p, d, {t["role"]: t["opinion"] for t in turns}


def excerpt(text):
    """Select complete qualitative clauses; keep unedited opinions in inputs.json."""
    kept = []
    for clause in re.split(r"[。；;]", text):
        clause = clause.strip()
        if not clause or re.search(
            r"\d|跨式|买方|卖方|结算价|盈亏|客户口径|持仓量|波动率点|标记|净额|方向一致|跳空段|错价交易|_+",
            clause,
        ):
            continue
        if (
            len(clause) > 85
            or len(clause) < 5
            or re.match(r"^(且|但属|也|同时|及|因此|故仅|仅属|其余)", clause)
        ):
            continue
        kept.append(clause + "。")
        if len(kept) == 2:
            break
    return "".join(kept)


def volatility_rows(p, d):
    pairs = {(v["symbol"], v["iv_basis"]): v for v in d["verified_volatility"]}
    check(len(pairs) == len(d["verified_volatility"]) and bool(pairs), "no verified volatility pairs")
    out = []
    for name in sorted(
        {c["scope"] for c in p["cards"].values() if c["field"] == "month_iv"} | {k[0] for k in pairs}
    ):
        for basis, desc in [("close", "收盘"), ("settle", "结算")]:
            x = pairs.get((name, basis))
            label = name[:6] + " · " + desc
            if x is None:
                out.append([label, "未核验", "缺少有效配对，不填补"])
                continue
            check(abs(x["iv_pct"] - x["rv_close_pct"] - x["iv_minus_rv_points"]) < 2.1e-6, "invalid spread")
            out.append(
                [
                    label,
                    f"{x['iv_minus_rv_points']:+.2f} 点",
                    f"IV {x['iv_pct']:.2f}% / {x['observations']}日 RV {x['rv_close_pct']:.2f}%",
                ]
            )
    return out


def sections_for(item):
    p, d, op = verify_record(item)
    if item["symbol"].startswith("AL"):
        from .aluminum_report import sections as aluminum_sections

        return aluminum_sections(item, p, d, op)
    if item["symbol"].startswith("AG"):
        from .silver_report import sections as silver_sections

        return silver_sections(item, p, d, op)
    if item["symbol"].startswith("AU"):
        from .gold_report import sections

        return sections(item, p, d, op)
    cards = p["cards"]
    symbol = item["symbol"]
    key = item["review_ref"]
    labels = {
        "POSITIVE": "偏多",
        "NEGATIVE": "偏空",
        "ABSTAIN": "弃权",
        "WATCH": "观察",
        "NO_SIGNAL": "无信号",
    }
    limit = {
        "MARKS_NOT_FILLS": "历史标记不能视为成交",
        "NO_SYNCHRONOUS_EXECUTION_QUOTES": "缺少同步可成交盘口",
        "RETROSPECTIVE_ONLY": "仅供事后复盘",
    }

    def one(field):
        return next((c["values"] for c in cards.values() if c["field"] == field and c["scope"] == symbol), {})

    def clean(s):
        return re.sub(r"[（(]?E[0-9a-f]{10}(?:[、,， ]*E[0-9a-f]{10})*[）)]?", "", s)

    def view(role):
        reason = excerpt(clean(op[role]["reason"]))
        return labels[op[role]["stance"]] + ("。摘录：" + reason if reason else "。完整发言见本地评审底稿。")

    def evidence_line(role):
        fields = {cards[k]["field"] for k in op[role]["supports"]}
        names = {
            "curve": "期限结构",
            "basis": "现货基差",
            "future": "期货价格",
            "futures_trend": "价格趋势",
            "warrants": "仓单",
            "weekly_stock": "周库存",
            "supply_demand": "全球供需",
            "month_iv": "分月 IV",
            "volatility": "波动率",
            "hf_rv": "高频 RV",
            "contract_rv": "同月 RV",
            "seat_positioning": "席位净差",
            "straddle_close": "收盘对冲",
            "straddle_settle": "结算对冲",
            "spot": "现货",
        }
        return "、".join(names.get(field, field) for field in sorted(fields))

    sections = []

    def add(title, headline, rows, note, roles):
        cited = list(dict.fromkeys(k for role in roles for k in op[role]["supports"]))
        if title.startswith("沪铜"):
            cited += [
                k
                for k, c in cards.items()
                if c["field"] in ("curve", "warrants", "basis", "future", "supply_demand")
            ]
        if title.startswith("多空"):
            cited += [k for k, c in cards.items() if c["field"] in ("warrants", "basis", "supply_demand")]
        if title.startswith("波动率"):
            cited += [k for fact in d["verified_volatility"] for k in fact["refs"]]
            cited += [
                k
                for k, c in cards.items()
                if c["field"] in ("straddle_close", "straddle_settle") and c["scope"] == symbol
            ]
        cited = list(dict.fromkeys(cited))
        sections.append(
            dict(
                symbol=symbol,
                label="沪铜联合评审",
                title=title,
                headline=headline,
                rows=rows,
                note=note,
                warnings=[],
                task=p["task_id"],
                version=key,
                refs=[
                    dict(
                        source="证据包 " + p["packet_id"][:16],
                        known_at=max(cards[k]["known_at"] for k in cited),
                    )
                ],
                latest=max(cards[k]["known_at"] for k in cited),
                citations=cited,
            )
        )

    counts = Counter(t["stance"] for t in op.values())
    pm = op["Portfolio Manager"]
    votes = "  ·  ".join(f"{labels[k]} {n}" for k, n in sorted(counts.items()))
    rows = []
    for c in sorted(cards.values(), key=lambda c: c["scope"]):
        if c["field"] == "curve":
            rows.append([c["scope"][:6], f"{c['values']['close']:,.0f}", "期货收盘价（元/吨）"])
    w = one("warrants")
    if not rows:
        raise ValueError("no visible maturity curve")
    price = one("future")
    if price.get("settle") is not None:
        rows.append([symbol[:6] + " · 结算", f"{price['settle']:,.0f}", "期货结算价（元/吨）"])
    basis = one("basis").get("legs.anchor.spot_minus_futures")
    if w:
        rows.append(["铜仓单余额", f"{w['volume']:,.0f} 吨", f"净变化 {w['change']:+,.0f} 吨"])
    if basis is not None:
        rows.append(["现货减期货", f"{basis:+,.0f} 元/吨", "同日收盘参照，非同步报价"])
    add(
        "沪铜｜研究结论与价格结构",
        f"最终裁决：{labels[d['final_trade_decision']]}   ·   {votes}",
        rows,
        "；".join(limit.get(v, v) for v in d["blockers"])
        + "。投票仅展示观点分布，不产生交易指令。\n投资经理："
        + view("Portfolio Manager")
        + "\n结构核验："
        + (
            "四个交割月收盘逐月走低，近强远弱。"
            if len(rows) >= 4
            and len([c for c in cards.values() if c["field"] == "curve"]) == 4
            and all(
                float(rows[j][1].replace(",", "")) > float(rows[j + 1][1].replace(",", "")) for j in range(3)
            )
            else "仅按上表各相邻月差判断。"
        )
        + "单一月差反转不代表整条曲线反转。",
        ["Portfolio Manager", "Market Analyst", "Fundamentals Analyst"],
    )
    ivrows = volatility_rows(p, d)
    costs = []
    for field, desc in [("straddle_close", "收盘"), ("straddle_settle", "结算")]:
        v = one(field)
        if v:
            check(abs(v["buyer_net"] + v["seller_net"] + 2 * v["fees"]) < 0.01, "inconsistent hedge costs")
            costs.append(f"{desc}换手 {v['turnover']:g} 手，成本 {v['fees']:,.0f} 元")
            ivrows.append(
                [
                    desc + "跨式 · 买方",
                    f"{v['buyer_net']:+,.0f} 元",
                    f"卖方 {v['seller_net']:+,.0f} 元，各扣成本",
                ]
            )
    add(
        "波动率与对冲损益",
        "同月 IV 减同期限历史收盘 RV；正负号不代表期权高估或低估。",
        ivrows,
        "收盘与结算分别配对；以交易日年化。跨式开仓即对冲，每日收盘调整同月期货。"
        + (
            f"样本：{symbol[:6]} 行权价 {one('straddle_close')['strike']:,.0f}，每腿 {one('straddle_close')['lots_per_leg']:g} 手。"
            if one("straddle_close")
            else "未取得收盘跨式路径。"
        )
        + "\n交易员："
        + view("Trader")
        + "\n账本核验："
        + "；".join(costs)
        + "。",
        ["Trader", "Conservative Analyst"],
    )
    for title, roles in [
        (
            "多空观点与核心分歧",
            [("多方", "Bull Researcher"), ("空方", "Bear Researcher"), ("研究经理", "Research Manager")],
        ),
        (
            "风控意见与证伪条件",
            [
                ("进取风控", "Aggressive Analyst"),
                ("保守风控", "Conservative Analyst"),
                ("中性风控", "Neutral Analyst"),
            ],
        ),
    ]:
        rows = [[label, labels[op[r]["stance"]], evidence_line(r)] for label, r in roles]
        note = "\n\n".join(label + "｜" + view(r) for label, r in roles)
        if title.startswith("风控"):
            from ..graph.review_quality_gate import facts

            hf = facts(p["scope"], cards).get("hf_rv")
            if hf:
                note += f"\n高频复核｜{symbol[:6]} {hf['observations']} 日、{hf['minutes']} 分钟采样，总 RV {hf['total_pct']}%，连续 RV {hf['continuous_pct']}%。日内对冲难以覆盖跳空风险；汇总值无法定位跳空时段。"
        else:
            w = one("warrants")
            a = one("basis").get("legs.anchor.spot_minus_futures")
            supply = one("supply_demand")
            if w and a is not None:
                note += f"\n核心分歧｜现货减期货为 {a:+,.0f} 元/吨，仓单净变化 {w['change']:+,.0f} 吨。近月定价能否由实物供需持续支撑，仍需结合后续库存变化判断。"
            if "refined_balance" in supply and "sa_refined_balance" in supply:
                period = next(
                    c["period"]
                    for c in cards.values()
                    if c["field"] == "supply_demand" and c["scope"] == symbol
                )
                note += f"\n{period} ICSG 全球精炼铜余额：未季调 {supply['refined_balance']:+g} 千吨，季调 {supply['sa_refined_balance']:+g} 千吨。"
        if title.startswith("风控"):
            note += "\n\n投资经理证伪条件｜" + clean(pm["falsifier"])
        else:
            note += "\n\n复核条件｜" + "；".join(
                c
                for c in clean(op["Research Manager"]["falsifier"]).split("；")
                if not re.search("CONTANGO|BACKWARDATION", c.upper())
            )
        add(
            title,
            "角色立场与定性摘录；数值按原始卡片复核。完整发言保留在底稿。",
            rows,
            note,
            [r for _, r in roles] + ["Portfolio Manager"],
        )
    return sections
