"""Ground the CU panel's technical claims in the role's own dated observations."""

import math
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

MARKET = "Market Analyst"
FUND = "Fundamentals Analyst"
RISK = "Conservative Analyst"
HINTS = {
    **{
        "al_" + k: "逐字复制该观察一次，勿添加数值。"
        for k in ("spread", "social", "demand", "stock", "output", "cost", "marks", "iv")
    },
    **{
        "silver_" + k: "只照录指定白银事实，勿添加数值。"
        for k in ("fit", "proxy", "receipt", "world", "industrial", "pmi", "basis", "marks", "iv")
    },
    **{
        k: "仅引用本角色指定的黄金卡，逐字照录观察句。"
        for k in ("macro", "rates", "flows", "world", "risk", "marks", "iv", "receipt")
    },
    "curve": "按交割月从近到远核对收盘；近高远低为Backwardation，反之Contango。反证可直接写两个月份的大小关系。",
    "supply": "ICSG 两列均为全球精炼铜，区别仅在是否季调。不要把季调解释成国内。",
    "hf_rv": "引用指定hf_rv，在理由中照录同窗总RV和连续RV，解释跳空对日内对冲的影响。波动率不可加，禁止相减估计跳空贡献。",
}


def _norm(text):
    return re.sub(r"[\s_]", "", unicodedata.normalize("NFKC", text).upper()).translate(
        str.maketrans("−–—", "---")
    )


def _finite(n):
    return type(n) in (float, int) and math.isfinite(n)


def _bad(code):
    raise ValueError("numeric " + code)


def _pct(n):
    return str((Decimal(str(n)) * 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def _curve(rows, anchor):
    points = []
    for k, c in rows:
        if c["field"] != "curve" or not re.fullmatch(
            re.escape(anchor[:2]) + r"\d{2}(?:0[1-9]|1[0-2])\.SHF", c["scope"]
        ):
            continue
        v = c["values"]
        price = v.get("close")
        if not _finite(price) or price <= 0:
            return None
        points.append((c["scope"], k, price, v))
    points.sort()
    if len(points) < 2 or points[0][0] != anchor or len({p[0] for p in points}) != len(points):
        return None
    for _, _, price, v in points:
        if "anchor_minus_close" in v and not math.isclose(
            points[0][2] - price, v["anchor_minus_close"], abs_tol=1e-7
        ):
            _bad("curve mismatch")
    deltas = [a[2] - b[2] for a, b in zip(points, points[1:])]
    kind = (
        "Backwardation"
        if min(deltas) > 0
        else "Contango"
        if max(deltas) < 0
        else "平坦"
        if not any(deltas)
        else "非单调"
    )
    volumes = [c.get("vol") for _, _, _, c in points]
    return dict(
        shape=kind, refs=[a[1] for a in points], contracts=[a[0][:6] for a in points], volumes=volumes
    )


def _hf(rows, anchor, day):
    vals = [c["values"] for _, c in rows if c["scope"] == anchor and c["field"] == "month_iv"]
    if len(vals) != 1:
        return None
    n = vals[0].get("term_trading_days")
    if type(n) is not int or n < 2:
        return None
    windows = [
        c["values"]
        for _, c in rows
        if c["field"] == "contract_rv" and c["scope"] == anchor and c["values"].get("observations") == n
    ]
    if len(windows) != 1:
        return None
    ref = windows[0]
    eligible = []
    for key, c in rows:
        if c["field"] != "hf_rv" or c["scope"] != anchor:
            continue
        a = c["values"]
        m = a.get("minutes")
        total = a.get("value")
        cont = a.get("continuous")
        if type(m) is not int or m not in (5, 15) or a.get("observations") != n:
            continue
        if a.get("annualization") != 252 or ref.get("annualization") != 252:
            continue
        if (
            a.get("end") != int(day)
            or ref.get("end") != int(day)
            or type(a.get("start")) is not int
            or a["start"] >= int(day)
            or a["start"] != ref.get("start")
        ):
            continue
        if _finite(total) and _finite(cont) and 0 <= cont <= total:
            eligible.append((m, key, total, cont))
    if not eligible:
        return None
    m, k, t, c = min(eligible)
    if sum(i[0] == m for i in eligible) != 1:
        return None
    return dict(
        ref=k,
        minutes=m,
        observations=n,
        start=ref["start"],
        end=ref["end"],
        symbol=anchor,
        total_pct=_pct(t),
        continuous_pct=_pct(c),
    )


def facts(scope, cards):
    sym = scope["symbols"][0]
    day = scope["day"]
    if not re.fullmatch(r"(?:AU|CU|AG|AL)\d{4}\.SHF", sym):
        return {}
    available = [
        (k, c)
        for k, c in cards.items()
        if c["use"] == "observation" and c.get("known_at") and c["known_at"] <= scope["as_of"]
    ]
    rows = [(k, c) for k, c in available if c["period"] == day]
    out = {}
    curve = _curve(rows, sym)
    if curve:
        out["curve"] = curve
    supply = [
        (k, c)
        for k, c in available
        if c["field"] == "supply_demand"
        and c["scope"] == sym
        and any("icsg" in s.lower() for s in c["source"])
        and re.fullmatch(r"\d{4}-\d{2}", c["period"])
        and c["period"].replace("-", "") <= day[:6]
    ]
    if sym.startswith("CU") and len(supply) == 1:
        k, c = supply[0]
        v = c["values"]
        raw = v.get("refined_balance")
        sa = v.get("sa_refined_balance")
        if _finite(raw) and _finite(sa):
            out["supply"] = dict(ref=k, period=c["period"], region="世界", raw_kt=raw, sa_kt=sa)
    h = _hf(rows, sym, day)
    if h:
        out["hf_rv"] = h
    return out


def _gold_duties(scope, cards, role):
    """Bind a short, recomputable observation to this role's own dated cards."""
    symbol = scope["symbols"][0]
    fields = {}
    for key, c in cards.items():
        if c["scope"] != symbol or c["use"] != "observation":
            continue
        field = c["field"]
        if not (
            field.startswith("gold_")
            or field in ("month_iv", "straddle_close", "straddle_settle", "warrants")
        ):
            continue
        if (
            field in fields
            or not c["known_at"]
            or c["known_at"] > scope["as_of"]
            or c["period"].replace("-", "") > scope["day"]
            or (not field.startswith("gold_") and c["period"].replace("-", "") != scope["day"])
        ):
            _bad("gold period or duplicate")
        fields[field] = (key, c["values"])
    duties = {}

    def use(name, wanted, sentence):
        if all(f in fields for f in wanted):
            duties[name] = dict(refs=[fields[f][0] for f in wanted], observation=sentence)

    if role == "Research Manager" and "gold_fit" in fields:
        v = fields["gold_fit"][1]
        if not (20 <= v["n"] <= 60 and 0 <= v["same_r2"] <= 1 and 0 <= v["prior_r2"] <= 1):
            _bad("gold fit")
        use(
            "macro",
            ["gold_fit"],
            f"同样本{v['n']}组，同日R²{_pct(v['same_r2'])}%，错时R²{_pct(v['prior_r2'])}%",
        )
    if role in (MARKET, "Bear Researcher"):
        if (role == MARKET) == ("options" not in scope["modules"]):
            use(
                "rates",
                ["gold_DFII10", "gold_DTWEXBGS", "gold_DEXCHUS"],
                "实际利率、广义美元与人民币汇率按各自观察日解读",
            )
    if role == FUND:
        use("flows", ["gold_gld", "gold_cot"], "GLD持金与COT非商业净仓只是需求和仓位代理")
        if "warrants" in fields:
            use("receipt", ["warrants"], f"黄金仓单余额{fields['warrants'][1]['volume']:g}千克")
    if role == "Bull Researcher":
        use(
            "world",
            ["gold_lbma", "gold_comex", "gold_DEXCHUS"],
            "伦敦定盘、COMEX结算与人民币汇率并非同步报价",
        )
    if role == "News Analyst":
        use("risk", ["gold_VIXCLS"], "VIX只作风险背景")
    if role == "Trader" and all(k in fields for k in ("straddle_close", "straddle_settle")):

        def result(k):
            v = fields["straddle_" + k][1]
            return "盈利" if v["buyer_net"] > 0 else "亏损" if v["buyer_net"] < 0 else "持平"

        use(
            "marks",
            ["straddle_close", "straddle_settle"],
            f"{symbol[:6]}跨式买方收盘{result('close')}、结算{result('settle')}",
        )
    if role == "Portfolio Manager":
        if "options" in scope["modules"]:
            use("iv", ["month_iv"], "同月隐波与历史波动的比较不构成交易信号")
            h = facts(scope, cards).get("hf_rv")
            if h and "month_iv" in fields and {"atm_iv", "rv_term"} <= fields["month_iv"][1].keys():
                ref, v = fields["month_iv"]
                total = cards[h["ref"]]["values"]["value"]

                def side(base):
                    return "高于" if v["atm_iv"] > base else "低于" if v["atm_iv"] < base else "等于"

                duties["iv"] = dict(
                    refs=[ref, h["ref"]],
                    observation=(
                        f"收盘隐波{side(v['rv_term'])}同窗日频收盘波动，{side(total)}同窗分钟总波动"
                    ),
                )
        else:
            use("macro", ["gold_fit"], "错时回归不证明因果")
    return duties


def _check_gold(op, scope, cards, role):
    reasons = _norm(op["reason"])
    refs = set(op["supports"])
    for duty in _gold_duties(scope, cards, role).values():
        if not set(duty["refs"]) <= refs or _norm(duty["observation"]) not in reasons:
            _bad("gold required observation")
    anchor = scope["symbols"][0]
    for raw in (op["reason"], op["falsifier"]):
        text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", _norm(raw))
        if re.search(
            r"ICSG|精炼铜|沪铜|CU\d{4}|(?:元|人民币)/吨|每手\d+(?:千克|吨)|(?:仓单|周库存)[^。;,]{0,18}(?<!千克)吨",
            text,
        ):
            _bad("gold product or unit")
        if re.search(r"每手(?!1000克)\d+克|(?<!\d)(?!1000克)\d+(?:吨|克)/手", text):
            _bad("gold lot")
        # Numeric observations belong to the deterministic tables. Remove only the
        # matching, required facts, not arbitrary text adjacent to those facts.
        if re.search(r"(?<!非)主力|主连", text):
            _bad("gold delivery not dominant")
        if re.search(
            r"(?:收盘|结算)(?:隐波|IV|隐含波动率).{0,8}(?:高于|低于|等于).{0,8}(?:分钟总|高频总)", text
        ):
            hf = facts(scope, cards).get("hf_rv")
            iv = [
                (k, c["values"])
                for k, c in cards.items()
                if c["field"] == "month_iv" and c["scope"] == anchor
            ]
            if not hf or len(iv) != 1 or not {iv[0][0], hf["ref"]} <= refs:
                _bad("gold frequency support")
            for m in re.finditer(
                r"(收盘|结算)(?:隐波|IV|隐含波动率)(?:均|显著|仍|略)?(高于|低于|等于)(?:同窗|同期|历史|当月)*(?:分钟总|高频总)",
                text,
            ):
                v = iv[0][1].get("atm_iv" if m[1] == "收盘" else "settle_iv")
                base = cards[hf["ref"]]["values"]["value"]
                if not _finite(v) or (v > base) - (v < base) != {"高于": 1, "低于": -1, "等于": 0}[m[2]]:
                    _bad("gold frequency direction")
        free = text
        for duty in assignment(scope, cards, role).values():
            free = free.replace(_norm(duty["observation"]), "")
        if re.search(
            r"\d+(?:\.\d+)?(?:%|元|手|克|吨|点|组)|(?:R2|拟合度|解释度|净额|损益|持金量)(?:仅|约|达|为|:|=|为负|为正)*[+-]?\d",
            free,
        ):
            _bad("gold extra amount")
        for clause in re.split(r"[。;,!?]", text):
            # A new contrast starts a new proposition, even within the same clause.
            for phrase in re.split("但|然而|却|而且", clause):
                if re.search(
                    "不(?:能|是|代表|意味着|构成|等于|支持|可|保证|证明|足以|应|足|说明|具备|视为|表明)|并非|无法|未必|未证实|没有证据|难以|缺乏|非可成交",
                    phrase,
                ):
                    continue
                if re.search(
                    r"(?:残差|未解释|剩余方差|VIX|GLD|COT).{0,15}(?:即|就是|属于|即为|代表|证明|说明|确认|等于|均为|来自|源于|=|反映|归因于|是|对应)避险|避险需求.{0,6}(?:解释了|贡献了|占比|占\d)|(?:回归|拟合|R2).{0,8}(?:证实|证明).{0,6}(?:因果|驱动)|(?:跨式|标记|历史|报价|回放|机会|盘口).{0,14}(?:可成交|可执行|无风险套利|保证获利)|(?:LBMA|COMEX|伦敦定盘|汇率).{0,18}(?:同步价差|同步成交|可交易基差)",
                    phrase,
                ):
                    _bad("gold inference")
                if _COND.search(phrase):
                    continue
                if re.search(
                    r"(?:月内|全月|本周|持续|连续多日).{0,6}仓单.{0,6}(?:不变|持平|上升|下降)|"
                    r"(?:未校正|未调整|原始)(?:的?R2|拟合度|解释度|已|为|也|是){0,5}负|"
                    r"(?:近端|短期|短窗)涨幅(?:高于|低于)(?:远端|长期|长窗)",
                    phrase,
                ):
                    _bad("gold unjustified window")
                if re.search(
                    r"(?:GLD|持金|非商业|净多|净仓|COT).{0,14}(?:偏高|高位|拥挤|偏低|低位|持续流入|持续流出)|(?:COMEX|LBMA|伦敦金).{0,12}(?:高于|低于|较|相比|超过).{0,8}(?:沪金|上金所|境内金价)|(?:仓单|库存).{0,9}(?:说明|表明|证明|等于)(?:总)?库存|(?:库存|周库存)(?:无变化|持平|不变)|(?:持仓|成交|量仓|量能|成交量|仓位)(?:量|均|仍|依然|较为|持续|保持|相对|基本)*(?:平稳|稳定|放大|萎缩|走高|走低|回落|增加|减少)",
                    phrase,
                ):
                    _bad("gold unsupported comparison")
                if re.search(
                    r"(?:沪金|期货|期价|本月|近月|合约)(?:价格|收盘价?|当日|收于|位于|较|处于)*(?:低于|高于|在)?现货(?:之下|之上)?|现货(?:价格|收盘价?|当日|收于|位于|较|处于)*(?:低于|高于)期货",
                    phrase,
                ):
                    basis = [
                        c["values"]["legs.anchor.spot_minus_futures"]
                        for c in cards.values()
                        if c["field"] == "basis" and c["scope"] == anchor
                    ]
                    sign = (
                        1
                        if re.search("低于现货|现货之下|现货高于期货", phrase)
                        else -1
                        if re.search("高于现货|现货之上|现货低于期货", phrase)
                        else 0
                    )
                    if sign and (len(basis) != 1 or sign * basis[0] <= 0):
                        _bad("gold basis direction")
            if _COND.search(clause):
                continue
            for m in re.finditer(r"(?:同日|错时)(?:配对|回归)?R2(?:约|为|:|=)?(\d+(?:\.\d+)?)%", clause):
                name = "same_r2" if m[0].startswith("同日") else "prior_r2"
                if not any(
                    cards[k]["field"] == "gold_fit" and _pct(cards[k]["values"][name]) == m[1] for k in refs
                ):
                    _bad("gold fit value")
            match = re.search(
                r"仓单(?:期末)?(?:余额|总量|量)?(?:为|:|共)?(\d+(?:\.\d+)?)(千克|公斤|克|手|张)", clause
            )
            if match and (
                match[2] not in ("千克", "公斤")
                or not any(
                    cards[k]["field"] == "warrants" and float(match[1]) == cards[k]["values"]["volume"]
                    for k in refs
                )
            ):
                _bad("gold receipt")
        for sentence in re.split("[。;!?]", text):
            if _COND.search(sentence) or re.search("无法|未必|不代表|不等于|并非|不能", sentence):
                continue
            if not re.search("跨式|买方|卖方", sentence):
                continue
            side = "buyer_net"
            codes = re.findall(r"AU\d{4}", sentence)
            code = (codes[0] + ".SHF") if codes else anchor
            for m in re.finditer(
                r"(收盘|结算)(?:路径|口径|标记|价|下|为|净|跨式|买方|卖方|均|都|端|后|录得|出现|仍)*(盈利|亏损|持平)",
                sentence,
            ):
                prefix = sentence[: m.end()]
                side = "seller_net" if prefix.rfind("卖方") > prefix.rfind("买方") else "buyer_net"
                name = "straddle_" + ("close" if m[1] == "收盘" else "settle")
                if not any(
                    cards[k]["field"] == name
                    and cards[k]["scope"] == code
                    and (cards[k]["values"][side] > 0) - (cards[k]["values"][side] < 0)
                    == {"盈利": 1, "亏损": -1, "持平": 0}[m[2]]
                    for k in refs
                ):
                    _bad("gold pnl sign")


def _silver_duties(scope, cards, role):
    anchor = scope["symbols"][0]
    fields = {}
    for k, c in cards.items():
        key = c["field"]
        if key not in {
            "silver_fit",
            "silver_pmi",
            "silver_slv",
            "silver_lbma",
            "warrants",
            "month_iv",
            "straddle_close",
            "straddle_settle",
            "basis",
        }:
            continue
        if c["scope"] != anchor or c["use"] != "observation":
            continue
        d = c["period"].replace("-", "")
        if (
            key in fields
            or not c.get("known_at")
            or c["known_at"] > scope["as_of"]
            or d > scope["day"]
            or (key not in ("silver_pmi", "silver_slv", "silver_lbma") and d != scope["day"])
        ):
            _bad("silver observation")
        fields[key] = (k, c["values"])
    duties = {}

    def use(label, keys, text):
        if all(k in fields for k in keys):
            duties["silver_" + label] = dict(refs=[fields[k][0] for k in keys], observation=text)

    fit = fields.get("silver_fit", (None, None))[1]
    if fit:
        if (
            not all(_finite(fit.get(k)) for k in ("n", "au", "cu", "both", "first", "last"))
            or type(fit["n"]) is not int
            or not 30 <= fit["n"] <= 60
            or not fit["first"] < fit["last"] == int(scope["day"])
            or not 0 <= min(fit["au"], fit["cu"]) <= max(fit["au"], fit["cu"]) <= fit["both"] + 1e-10
            or not 0 <= fit["both"] <= 1
        ):
            _bad("silver fit")
        if role == "Research Manager":
            use(
                "fit",
                ["silver_fit"],
                f"同月{fit['n']}组，沪金单因子解释度{_pct(fit['au'])}%，加入沪铜后为{_pct(fit['both'])}%",
            )
        if role == "Portfolio Manager":
            use("proxy", ["silver_fit"], "金铜联动不能证明工业用银需求变化")
    joint = "options" in scope["modules"]
    if role == "Trader" and not joint:
        use("basis", ["basis"], "递延价差不能直接视为即期基差")
    if role == "Aggressive Analyst":
        use("proxy", ["silver_fit"], "价格联动不等于预测能力")
    if role == "Conservative Analyst" and not joint:
        use("proxy", ["silver_fit"], "共同风险暴露也可能造成价格联动")
    if role == "Neutral Analyst":
        if joint:
            use("iv", ["month_iv"], "历史波动对照不能判断隐波是否错价")
        else:
            use("proxy", ["silver_fit"], "两种单因子解释度不能相加")
    if role == "Social Analyst":
        use("world", ["silver_slv"], "基金持银存量不是社交情绪证据")
    if role == "News Analyst":
        use("pmi", ["silver_pmi"], "月度制造业景气不能替代当日新闻")
    if role == FUND:
        if "warrants" in fields:
            w = fields["warrants"][1]
            if not _finite(w.get("volume")) or w["volume"] < 0:
                _bad("silver warrants")
            use("receipt", ["warrants"], f"白银仓单余额{w['volume']:.0f}千克，不等于周库存")
        use("pmi", ["silver_pmi"], "制造业景气只作工业背景")
    if role == "Bull Researcher":
        use("world", ["silver_slv", "silver_lbma"], "伦敦定盘与白银基金持仓只作贵金属背景")
    if role == "Bear Researcher":
        use("industrial", ["silver_pmi", "silver_fit"], "沪铜与制造业指标均不是直接用银量")
    if role == MARKET and "basis" in fields:
        gap = fields["basis"][1]["legs.anchor.spot_minus_futures"]
        use(
            "basis",
            ["basis"],
            "递延价" + ("高于" if gap > 0 else "低于" if gap < 0 else "等于") + "期货收盘价",
        )
    if role == "Trader" and {"straddle_close", "straddle_settle"} <= fields.keys():

        def outcome(b):
            book = fields["straddle_" + b][1]
            if book.get("kg_per_lot") != 15 or not _finite(book.get("buyer_net")):
                _bad("silver lot")
            return "盈利" if book["buyer_net"] > 0 else "亏损" if book["buyer_net"] < 0 else "持平"

        use(
            "marks",
            ["straddle_close", "straddle_settle"],
            f"该合约跨式买方收盘{outcome('close')}、结算{outcome('settle')}",
        )
    if role == "Portfolio Manager" and "month_iv" in fields:
        h = facts(scope, cards).get("hf_rv")
        ref, v = fields["month_iv"]
        if h and all(_finite(v.get(k)) for k in ("atm_iv", "rv_term")):

            def compare(base):
                return "高于" if v["atm_iv"] > base else "低于" if v["atm_iv"] < base else "等于"

            duties["silver_iv"] = dict(
                refs=[ref, h["ref"]],
                observation=f"收盘隐波{compare(v['rv_term'])}同窗日频收盘波动，{compare(cards[h['ref']]['values']['value'])}同窗分钟总波动",
            )
    return duties


def _check_silver(op, scope, cards, role):
    text = _norm(op["reason"])
    for key, duty in assignment(scope, cards, role).items():
        if not key.startswith("silver_") and key != "hf_rv":
            continue
        sentence = _norm(duty["observation"])
        if text.count(sentence) != 1 or not set(duty["refs"]) <= set(op["supports"]):
            _bad("silver required observation")
        if re.search(r"(?:不|未|并非|否认|并不是)" + re.escape(sentence), text):
            _bad("silver reversed observation")
        text = text.replace(sentence, "", 1)
    for block in (text, _norm(op["falsifier"])):
        if re.search(
            r"银价对(?:金|铜|沪金|沪铜)解释|(?:成交量?|持仓量?|量能|量仓).{0,5}(?:放大|平稳|萎缩|回落|缩小|稳定|增加|下降|上升|走高|走低)",
            block,
        ) and not _COND.search(block):
            _bad("silver unsupported trend")
        if re.search(r"半数|一半|过半|百分之|[一二三四五六七八九十]成|买权|卖权|看涨期权|看跌期权", block):
            _bad("silver unsupported magnitude or leg")
        if re.search(r"夏普|SHARPE|席位|开盘价|递延.{0,10}(?:同向|反向)|仓单.{0,6}仓库库存|所内价差", block):
            _bad("silver unsupported metric")
        if re.search(r"ICSG|主力|主连|元/克|元/吨|仓单.{0,12}吨|黄金仓单|GLD|\d|精炼铜|高估|低估错价", block):
            _bad("silver unit or unverified number")
        if re.search(
            r"贴水|升水|(?:沪铜|铜价|铜)(?:解释度|联动)(?:更强|更高)|(?:日间撮合之外|盘外发生)|量能配合|窗口涨幅",
            block,
        ):
            _bad("silver extra claim")
        if any(c["field"] == "month_iv" and c["scope"] == scope["symbols"][0] for c in cards.values()):
            if re.search(r"(?:缺少|缺乏|没有|未见)(?:同月)?(?:隐含波动率|隐波|IV)(?!序列|历史|路径)", block):
                _bad("silver visible volatility")
        for clause in re.split(r"[。;,!?]|但是|但|然而|却", block):
            if re.search(
                r"(?:不(?:能|是|代表|意味着|等于|证明|说明|表明|可|构成|足以|一定)|并非|无法|未必|没有证据|缺乏|难以|未证实)",
                clause,
            ):
                continue
            if re.search(
                r"(?:回归|联动|拟合|铜价|沪铜|仓单|残差|景气|PMI|金价|基金持仓).{0,16}(?:反映|意味|确认|证明|代表|就是|主导|说明|对应|表明|等于|源于|带动|导致|=).{0,9}(?:工业|用银|需求|光伏|短缺|库存|避险|因果)|可成交|可套利|可执行|保证盈利",
                clause,
            ):
                _bad("silver inference")
            if not _COND.search(clause) and re.search(
                r"(?:需求|用银量|持银量|周库存|资金|实物消费|基金持仓)(?:已|持续|明显|大幅|正在|出现)*(?:增长|增加|上升|扩大|走弱|下滑|减少|下降|收缩|流入|流出|旺盛|回暖|走强|改善)|(?:分钟|日频|隐波|IV|递延价|期货价).{0,12}(?:高于|低于|等于)|(?:递延|现货)(?:价|价格)?(?:升水|贴水)",
                clause,
            ):
                _bad("silver unsupported comparison")


def _aluminum_duties(scope, cards, role):
    sym = scope["symbols"][0]
    fields = {}
    for ref, c in cards.items():
        k = c["field"]
        if (
            c["scope"] != sym
            or c["use"] != "observation"
            or (
                not k.startswith("al_")
                and k
                not in (
                    "basis",
                    "warrants",
                    "weekly_stock",
                    "future",
                    "month_iv",
                    "straddle_close",
                    "straddle_settle",
                )
            )
        ):
            continue
        period = c["period"].replace("-", "")
        if (
            k in fields
            or not c.get("known_at")
            or c["known_at"] > scope["as_of"]
            or not re.fullmatch(r"\d{8}", period)
            or period > scope["day"]
            or (
                k not in ("weekly_stock", "al_social", "al_pmi", "al_export", "al_output")
                and period != scope["day"]
            )
        ):
            _bad("aluminum date or duplicate")
        fields[k] = (ref, c["values"])
    duties = {}

    def use(tag, names, text):
        if all(k in fields for k in names):
            duties["al_" + tag] = dict(refs=[fields[k][0] for k in names], observation=text)

    if "al_inputs" in fields:
        pair = fields["al_inputs"][1]
        if (
            pair.get("delivery") != int(sym[2:6])
            or "future" not in fields
            or pair.get("al_close") != fields["future"][1]["close"]
            or not _finite(pair.get("ao_close"))
            or pair["ao_close"] <= 0
        ):
            _bad("aluminum price pair")

    def direction(x):
        return "增加" if x > 0 else "减少" if x < 0 else "持平"

    joint = "options" in scope["modules"]
    if role == MARKET:
        use("spread", ["basis", "al_premium"], "长江参考基差与上海升贴水报价口径不同")
    if role == "Social Analyst":
        use("social", ["al_social"], "社会库存不是市场情绪调查")
    if role == "News Analyst":
        use("demand", ["al_pmi"], "制造业月度景气不能替代当日新闻")
    if role == FUND:
        if "warrants" in fields:
            w = fields["warrants"][1]
            use(
                "stock",
                ["warrants"],
                f"铝注册仓单余额{w['volume']:g}吨"
                if w["volume"] < 1e6
                else f"铝注册仓单余额{w['volume']:.0f}吨",
            )
        use("social", ["al_social", "weekly_stock"], "社会库存与交易所周库存不能相加")
        use("output", ["al_output"], "产量估计不能替代供需平衡")
    if role == "Bull Researcher" and "warrants" in fields:
        use("stock", ["warrants"], "注册仓单较前日" + direction(fields["warrants"][1]["change"]))
    if role == "Bear Researcher" and "al_social" in fields and "change" in fields["al_social"][1]:
        use("social", ["al_social"], "社会库存较上次观察" + direction(fields["al_social"][1]["change"]))
    if role in ("Research Manager", "Portfolio Manager") or (role == "Trader" and not joint):
        use("cost", ["al_inputs"], "氧化铝取同月期货，电价情景不能证明实际冶炼利润")
    if role in ("Research Manager", "Aggressive Analyst", "Neutral Analyst"):
        use("demand", ["al_export"], "未锻轧铝及铝材出口量不代表国内终端消费")
    if role == RISK and not joint:
        use("social", ["al_social", "warrants"], "仓单与社库的变化不能直接相抵")
    if role == "Trader" and {"straddle_close", "straddle_settle"} <= fields.keys():

        def verdict(k):
            book = fields[k][1]
            if book.get("tonnes_per_lot") != 5 or not _finite(book.get("buyer_net")):
                _bad("aluminum lot")
            return "盈利" if book["buyer_net"] > 0 else "亏损" if book["buyer_net"] < 0 else "持平"

        use(
            "marks",
            ["straddle_close", "straddle_settle"],
            f"跨式买方收盘{verdict('straddle_close')}、结算{verdict('straddle_settle')}",
        )
    if joint and role == "Portfolio Manager" and "month_iv" in fields:
        ref, v = fields["month_iv"]
        h = facts(scope, cards).get("hf_rv")
        if h and all(_finite(v.get(k)) for k in ("atm_iv", "rv_term", "settle_iv")):

            def side(x, y):
                return "高于" if x > y else "低于" if x < y else "等于"

            total = cards[h["ref"]]["values"]["value"]
            duties["al_iv"] = dict(
                refs=[ref, h["ref"]],
                observation=(
                    f"收盘隐波{side(v['atm_iv'], v['rv_term'])}同窗日频波动，结算隐波{side(v['settle_iv'], v['rv_term'])}同窗日频波动，收盘隐波{side(v['atm_iv'], total)}同窗分钟总波动"
                ),
            )
    return duties


def _check_aluminum(op, scope, cards, role):
    reason = _norm(op["reason"])
    for duty in assignment(scope, cards, role).values():
        sentence = _norm(duty["observation"])
        if (
            reason.count(sentence) != 1
            or not set(duty["refs"]) <= set(op["supports"])
            or re.search(r"(?:并非|不是|未见|否认|不)" + re.escape(sentence), reason)
        ):
            _bad("aluminum required observation")
        reason = reason.replace(sentence, "", 1)
    for block in (reason, _norm(op["falsifier"])):
        if re.search(
            r"\d|主力|主连|千克|公斤|每克|ICSG|买权|卖权|升水|(?<!升)贴水|注销量为|高估|低估|SHARPE|夏普",
            block,
        ):
            _bad("aluminum unsupported metric")
        if re.search(r"末端补一句|指定句|必须照录|原样复制|标记均为负|电价情景已验证", block):
            _bad("aluminum unsupported text")
        if role == MARKET and re.search("隐波|波动|前瞻|期权|仓单增减|成交量放大", block):
            _bad("aluminum market scope")
        if re.search(
            r"(?:隐波|隐含波动|波动率|前瞻波动|点差).{0,9}(?:回落|上行|上升|走低|持续|为负|为正|骤升)", block
        ):
            _bad("aluminum unsupported vol")
        for s in re.split(r"[。;,!?]|但|然而|却", block):
            if re.search(
                r"(?:不能|不代表|不等于|不足以|并非|不是|不可|没有|不证明|缺少|缺乏|未必|未证实|无法|难以|不应|非成交|不构成)",
                s,
            ):
                continue
            if re.search(
                r"可成交|可执行|保证获利|无风险套利|(?:情景|余额|价差|余量|测算).{0,16}(?:就是|即|代表|证明|反映|等于|为|=|是|确认|算出).{0,8}(?:利润|盈利|亏损)|(?:仓单|社库|社会库存|周库存).{0,12}(?:相加|加总|合计|等于|相抵|就是|抵消|可替代)|(?:出口|PMI|仓单|社库|产量).{0,10}(?:证明|意味着|确认|表明|代表|导致).{0,8}(?:内需|消费|需求|短缺|过剩)",
                s,
            ):
                _bad("aluminum inference")
            if not _COND.search(s) and re.search(
                r"(?:实际电价|冶炼利润|吨铝利润|铝厂利润|实际利润|电价|需求|消费|量能|成交量|社库|仓单|库存|产量|开工率)(?:已|持续|明显|正在|确定|实现|较前日|较上次|环比|同比|出现|为)*(?:增加|减少|扩张|回升|增长|盈利|亏损|转正|收窄|扩大|下降|上升|走强|走弱|转弱|放大|稳定|强劲|回暖|显著|为正|为负)|(?:隐波|隐含波动率|IV|波动率|期价|现货价).{0,12}(?:高于|低于|等于)",
                s,
            ):
                _bad("aluminum unverified direction")


def assignment(scope, cards, role):
    f = facts(scope, cards)
    a = _gold_duties(scope, cards, role) if scope["symbols"][0].startswith("AU") else {}
    if scope["symbols"][0].startswith("AG"):
        a = _silver_duties(scope, cards, role)
    if scope["symbols"][0].startswith("AL"):
        a = _aluminum_duties(scope, cards, role)
    if role == MARKET and "curve" in f:
        c = f["curve"]
        a["curve"] = {"refs": c["refs"], "observation": "收盘曲线为" + c["shape"]}
    if role == FUND and "supply" in f:
        s = f["supply"]
        a["supply"] = {
            "refs": [s["ref"]],
            "observation": f"ICSG {s['period']} 全球精炼铜平衡：未季调{s['raw_kt']:+g}千吨，季调{s['sa_kt']:+g}千吨",
        }
    if role == RISK and "hf_rv" in f:
        h = f["hf_rv"]
        a["hf_rv"] = {
            "refs": [h["ref"]],
            "observation": f"{h['symbol'][:6]} {h['observations']}日{h['minutes']}分钟总RV{h['total_pct']}%、连续RV{h['continuous_pct']}%",
        }
    return a


_KIND = re.compile(
    r"BACKWARDATION|BACK(?![A-Z])|反向市场|近强远弱|近高远低|CONTANGO|正向市场|近弱远强|近低远高|非单调|平坦"
)
_COND = re.compile("如果|若|一旦|假设|未来|后续|届时|如出现")


def _kind(word):
    if word in ("平坦", "非单调"):
        return word
    return "Contango" if word in ("CONTANGO", "正向市场", "近弱远强", "近低远高") else "Backwardation"


def _implied(sentence):
    pair = re.search(
        r"((?:CU|AU|AG|AL)\d{4}|近月|远月)(?:期货|合约)?(?:收盘价?|价格)?(升过|高于|超过|升破|大于|低于|小于|跌破|跌至|下穿|>|<)(?:锚点)?((?:CU|AU|AG|AL)\d{4}|近月|远月)",
        sentence,
    )
    if not pair:
        return None
    if pair[1] == pair[3] or pair[1].startswith(("CU", "AU", "AG", "AL")) != pair[3].startswith(
        ("CU", "AU", "AG", "AL")
    ):
        return None
    near = pair[1] == "近月" if not pair[1].startswith(("CU", "AU", "AG", "AL")) else pair[1] < pair[3]
    higher = pair[2] in ("升过", "高于", "超过", "升破", "大于", ">")
    return "Backwardation" if higher == near else "Contango"


def _check_curve(text, curve):
    observed = False
    for part in re.split("[。;!?]", text):
        # A conditional can name the original thesis after the proposed reversal.
        # Only test a label as hypothetical when it describes the new price order.
        conditional = _COND.search(part)
        implied = _implied(part)
        for hit in _KIND.finditer(part):
            prefix = part[: hit.start()]
            future = conditional and conditional.start() < hit.start()
            if future and (
                not implied
                or re.match(
                    r"(?:的|及|与|和|判断|结构|论点|假设){0,3}[^,。;]{0,12}(?:失效|推翻|不成立|证伪|被否定)",
                    part[hit.end() :],
                )
            ):
                continue
            if hit[0] in ("平坦", "非单调") and not re.search("曲线|期限|全段|各月|月差|价格", part):
                continue
            expected = implied if future else curve["shape"]
            if re.search(r"无法判断$|不能称为$|不一定是$", prefix):
                continue
            negated = bool(re.search(r"并非$|不是$|不属于$|未形成$", prefix))
            if (_kind(hit[0]) == expected) == negated:
                _bad("curve definition")
            if not future and not negated:
                observed = True
        vol = re.search("成交量[^,。;]{0,14}逐月(递减|递增|走低|走高|下降|上升)", part)
        if vol and (not conditional or conditional.start() > vol.start()):
            vals = curve["volumes"]
            up = vol[1] in ("递增", "走高", "上升")
            if not all(_finite(v) for v in vals) or not all(
                (a < b if up else a > b) for a, b in zip(vals, vals[1:])
            ):
                _bad("curve volume")
    return observed


def _check_supply(text, s):
    if not re.search("ICSG|精炼铜平衡|季调|全球平衡|国内平衡", text):
        return
    for clause in re.split("[。,;()]", text):
        if re.search("国内|中国|境内", clause) and not re.search(
            "无法|不代表|不能|不等于|不含|不等同|并非|缺少|没有|不是|另需|不涉及", clause
        ):
            if re.search("平衡|口径|季调|盈余|缺口|过剩|短缺|千吨|国内余额|中国余额", clause):
                _bad("icsg world scope")
        if _COND.search(clause):
            continue
        for item in re.split(r"(?<!未)(?<!非)(?=季调(?:后|口径|平衡|[+-]|为|盈余|缺口))", clause):
            if not item:
                continue
            adjusted = bool(re.search("(?<!未)(?<!非)季调|季节调整后|SAREFINED", item))
            value = s["sa_kt"] if adjusted else s["raw_kt"]
            label = re.search("缺口|短缺|盈余|过剩", item)
            if (
                label
                and not re.search("并非|不是|未必", item)
                and (not value or (value < 0) != (label[0] in ("缺口", "短缺")))
            ):
                _bad("icsg direction")
            for hit in re.finditer(r"([+-]?\d+(?:\.\d+)?)(千吨|万吨|吨|KT)", item):
                if not re.search("平衡|季调|盈余|缺口|短缺|过剩|余额|ICSG", item) or re.search(
                    "库存|仓单|产量|消费", item
                ):
                    continue
                actual = Decimal(hit[1]) * {"千吨": 1, "万吨": 10, "吨": Decimal("0.001"), "KT": 1}[hit[2]]
                expected = abs(value) if label and not hit[1].startswith(("+", "-")) else value
                if actual != Decimal(str(expected)):
                    _bad("icsg amount")


def _check_balances(reason, s):
    dates = re.findall(r"ICSG(?:报告|数据|全球)?(?:为|:)?(20\d\d)[年/-](\d{1,2})", reason)
    if any(f"{year}-{int(month):02}" != s["period"] for year, month in dates):
        _bad("icsg period")
    if re.search(r"同期(?:的)?(?:仓单|周库存)", reason):
        _bad("icsg period")
    amounts = re.findall(
        r"(?:未季调|非季调|原始|季调(?:后)?)[^；。;,]{0,10}?[+-]?\d+(?:\.\d+)?(?:千吨|万吨|吨|KT)", reason
    )
    if len(amounts) < 2:
        _bad("icsg support")


def _cross_month_claims(text, cards, refs):
    """Both bases across multiple maturities is a universal claim, not one example."""
    for part in re.split("[。;,!?]", text):
        if _COND.search(part):
            continue
        if re.search(r"(?:高频|分钟)(?:总|连续|日内)?(?:RV|实现波动率)", part) and not any(
            cards[k]["field"] == "hf_rv" for k in refs
        ):
            _bad("hf support")
        claim = re.search(
            r"((?:CU|AU|AG|AL)\d{4}(?:[/、](?:CU|AU|AG|AL)?\d{4})+)(?:的)?收盘(?:与|和|及|、)结算(?:口径)?IV均(高|低)于(?:同窗|历史)*RV",
            part,
        )
        if not claim:
            continue
        for month in re.findall(r"\d{4}", claim[1]):
            rows = [
                (k, c["values"])
                for k, c in cards.items()
                if c["field"] == "month_iv"
                and c["scope"] == claim[1][:2] + month + ".SHF"
                and c["use"] == "observation"
            ]
            if len(rows) != 1 or rows[0][0] not in refs:
                _bad("multiple month support")
            v = rows[0][1]
            direction = 1 if claim[2] == "高" else -1
            if not all(_finite(v.get(k)) for k in ("atm_iv", "settle_iv", "rv_term")) or any(
                direction * (v[k] - v["rv_term"]) <= 0 for k in ("atm_iv", "settle_iv")
            ):
                _bad("multiple month direction")


def _check_hf(text, h):
    pattern = (
        re.escape(h["symbol"][:2])
        + r"(\d{4})(?:\.SHF)?(\d+)(?:个交易)?日(\d+)分钟总RV(?:为|约|:)?(\d+(?:\.\d+)?)%[、,;]?连续RV(?:为|约|:)?(\d+(?:\.\d+)?)%"
    )
    hit = re.search(pattern, text)
    if (
        not hit
        or hit[1] != h["symbol"][2:6]
        or int(hit[2]) != h["observations"]
        or int(hit[3]) != h["minutes"]
        or Decimal(hit[4]) != Decimal(h["total_pct"])
        or Decimal(hit[5]) != Decimal(h["continuous_pct"])
    ):
        _bad("hf window and values")
    if not re.search(
        "(?:跳空|隔夜|跳跃|总波动|连续部分|日内).{0,25}(?:对冲|覆盖|低估|高估|捕捉|复制)|(?:对冲|覆盖).{0,20}(?:跳空|隔夜|连续部分)",
        text,
    ):
        _bad("hf hedge impact")
    if re.search(r"(?:跳空|跳跃|隔夜)(?:部分|贡献|波动率?|风险)?(?:约为|为|约|:|=)?[+-]?\d", text):
        _bad("hf variance attribution")
    if re.search(
        r"(?:能由|可被|可以|可|能够)(?:靠|由)?(?:日内)?(?:对冲)?完全(?:覆盖|消除|对冲)", text
    ) and not re.search(r"不能|不可|无法|难以|未必", text):
        _bad("hf hedge impact")


def _boundaries(text, curve):
    for sentence in re.split(r"[。;!?]", text):
        if not sentence:
            continue
        if curve and len(curve["contracts"]) > 2:
            for hit in _KIND.finditer(sentence):
                before = sentence[: hit.start()]
                clause = before.rsplit(",", 1)[-1]
                if not re.search(
                    r"曲线|全段|全期限|整条|(?:BACKWARDATION|CONTANGO)转为|[（(]转(?:为)?$", clause
                ):
                    continue
                # Scope a negation to the actual label, never to a later consequence.
                if re.search("不能|无法|不足以|不等于|未必|不代表|并非|不意味|不可", clause):
                    continue
                if re.match(r"[^,;。]{0,9}(?:失效|推翻|不成立|证伪)", sentence[hit.end() :]):
                    continue
                legs = set(re.findall(r"(?:CU|AU|AG|AL)\d{4}", before))
                if not (len(legs) >= 2 or re.search("近月.*远月|月差", before)):
                    continue
                if re.search("全部相邻|所有相邻|各相邻", before):
                    continue
                if not _COND.search(before) and legs == set(curve["contracts"]):
                    continue
                if re.search(r"高于|低于|跌破|突破|升过|上穿|下穿|反转|回落至|转负|转正|[<>]", before):
                    _bad("local spread is not full curve")
        for clause in sentence.split(","):
            if re.search(
                "不能|无法|不足以|不等于|未必|不代表|不可|不确定|并非|未证实|不明|未知|未确认|不得|难以判断",
                clause,
            ):
                continue
            if re.search(
                r"(?:KNOWNAT|入库|可见|采集).{0,10}(?:就是|为|等于|即|=)(?:官方)?(?:发布|公布|披露)", clause
            ):
                _bad("visibility not publication")
            if _COND.search(clause):
                continue
            if re.search(
                r"(?:\d{4}[-/.年]?\d{2}[-/.月]?\d{2}|\d+月\d+日|\d{1,2}:\d{2}).{0,10}(?:发布|公布|披露)|(?:发布|公布|披露)(?:日|时间|于|为|:|在|是){0,4}\d",
                clause,
            ):
                _bad("publication unavailable")
            if re.search(
                r"(?:盘中|日内|隔夜|夜盘|开盘|午间|早盘|午盘|收盘)(?:的|出现|发生|发生了|存在)?跳空(?:抬高|拉高|贡献|导致|主导|推高|造成|占|为|出现在|集中)|跳空(?:主要|全部|均|显著)?(?:来自|源自|发生在|发生于|集中在|集中于|位于|为)(?:盘中|日内|隔夜|夜盘|开盘|午间|早盘|午盘|收盘|\d{1,2}:\d\d)",
                clause,
            ):
                _bad("jump timing unavailable")


def _check_dates_and_sides(text, cards):
    for c in cards.values():
        if c["field"] not in ("warrants", "weekly_stock"):
            continue
        name = "仓单" if c["field"] == "warrants" else "周库存"
        date = r"(20\d{2})[-年/]?(\d{2})[-月/]?(\d{2})日?"
        for clause in re.split(r"[。,;!?]", text):
            if _COND.search(clause) or name not in clause:
                continue
            match = re.search(date + r"(?:的)?" + name, clause) or re.search(
                name + r"(?:截至|日期为|为|日为|截至于|期末为)?" + date, clause
            )
            if match and "".join(match.groups()) != str(c["period"]).replace("-", ""):
                _bad("wrong observation date")
    for sentence in re.split(r"[。;!?]", text):
        if _COND.search(sentence):
            continue
        if re.search(
            r"(收盘.{0,5}结算|两套).{0,16}(买卖双方|买卖两侧).{0,8}(符号相反|方向相反|反号)", sentence
        ):
            _bad("ambiguous hedge sides")


def validate_quality(op, scope, cards, role):
    if scope["symbols"][0].startswith("AU"):
        _check_gold(op, scope, cards, role)
    if scope["symbols"][0].startswith("AG"):
        _check_silver(op, scope, cards, role)
    if scope["symbols"][0].startswith("AL"):
        _check_aluminum(op, scope, cards, role)
    f = facts(scope, cards)
    refs = set(op["supports"])
    reason = _norm(op["reason"])
    texts = (reason, _norm(op["falsifier"]))
    for text in texts:
        _check_dates_and_sides(text, cards)
        _boundaries(text, f.get("curve"))
        _cross_month_claims(text, cards, refs)
    if "curve" in f:
        curve = f["curve"]
        observed = _check_curve(reason, curve)
        _check_curve(texts[1], curve)
        if role == MARKET and (not observed or not set(curve["refs"]) <= refs):
            _bad("curve support")
    if "supply" in f:
        s = f["supply"]
        for text in texts:
            _check_supply(text, s)
        if role == FUND and (
            s["ref"] not in refs
            or not re.search("全球|世界", reason)
            or not re.search("未季调|非季调|原始", reason)
            or not re.search("(?<!未)(?<!非)季调|两口径", reason)
        ):
            _bad("icsg support")
        if role == FUND:
            _check_balances(reason, s)
    if role == RISK and "hf_rv" in f:
        h = f["hf_rv"]
        if h["ref"] not in refs:
            _bad("hf support")
        _check_hf(reason, h)
    elif role == RISK and "hf_rv" not in f and re.search("分钟总RV|分钟连续RV", reason):
        _bad("hf unavailable")
