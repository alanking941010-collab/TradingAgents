"""Ground the CU panel's technical claims in the role's own dated observations."""

import math
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

MARKET = "Market Analyst"
FUND = "Fundamentals Analyst"
RISK = "Conservative Analyst"
HINTS = {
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
        if c["field"] != "curve" or not re.fullmatch(r"CU\d{2}(?:0[1-9]|1[0-2])\.SHF", c["scope"]):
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
    if type(n) != int or n < 2:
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
        if type(m) != int or m not in (5, 15) or a.get("observations") != n:
            continue
        if a.get("annualization") != 252 or ref.get("annualization") != 252:
            continue
        if (
            a.get("end") != int(day)
            or ref.get("end") != int(day)
            or type(a.get("start")) != int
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
    if not re.fullmatch(r"CU\d{4}\.SHF", sym):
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
    if len(supply) == 1:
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


def assignment(scope, cards, role):
    f = facts(scope, cards)
    a = {}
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
        r"(CU\d{4}|近月|远月)(?:期货|合约)?(?:收盘价?|价格)?(升过|高于|超过|升破|大于|低于|小于|跌破|跌至|下穿|>|<)(?:锚点)?(CU\d{4}|近月|远月)",
        sentence,
    )
    if not pair:
        return None
    if pair[1] == pair[3] or pair[1].startswith("CU") != pair[3].startswith("CU"):
        return None
    near = pair[1] == "近月" if not pair[1].startswith("CU") else pair[1] < pair[3]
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
            r"(CU\d{4}(?:[/、](?:CU)?\d{4})+)(?:的)?收盘(?:与|和|及|、)结算(?:口径)?IV均(高|低)于(?:同窗|历史)*RV",
            part,
        )
        if not claim:
            continue
        for month in re.findall(r"\d{4}", claim[1]):
            rows = [
                (k, c["values"])
                for k, c in cards.items()
                if c["field"] == "month_iv"
                and c["scope"] == "CU" + month + ".SHF"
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
    pattern = r"CU(\d{4})(?:\.SHF)?(\d+)(?:个交易)?日(\d+)分钟总RV(?:为|约|:)?(\d+(?:\.\d+)?)%[、,;]?连续RV(?:为|约|:)?(\d+(?:\.\d+)?)%"
    hit = re.search(pattern, text)
    if (
        not hit
        or "CU" + hit[1] + ".SHF" != h["symbol"]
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
                legs = set(re.findall(r"CU\d{4}", before))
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
