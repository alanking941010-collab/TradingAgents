"""Typed scenario comparisons and narrowly scoped Chinese earnings-claim checks."""

import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP

D = Decimal
SCALES = {
    "元": 1,
    "万": 10000,
    "万元": 10000,
    "百万": 10**6,
    "百万元": 10**6,
    "亿": 10**8,
    "亿元": 10**8,
    "十亿": 10**9,
    "十亿元": 10**9,
}
AMOUNT = re.compile(r"(?P<n>[+-]?\d+(?:\.\d+)?)(?P<u>十亿元?|百万元?|亿元?|万元?|元)")
PE = re.compile(r"(?:PE(?:TTM)?(?:为|取|=|按)?(15|18|20)(?!\d|\.\d)|(?<![\d.])(15|18|20)倍)")
ROLL = re.compile(r"TTM|滚动|近四季|过去四季|最近四季")
DOWN = r"跌破|下穿|下滑至|降至|跌至|跌到|回落至|降到|下探至|跌到低于|掉到|下破|跌回"
UP = r"突破|上穿|上升至|回升至|升至|涨至|增至|升到|超过|高于|高出|大于|站上|达到"
LOW = r"低于|不足|小于|低于|低过|少于|尚差|相差|还差|仍差|缺口|尚缺"
MOTION = re.compile(rf"({DOWN}|{UP}|{LOW}|等于|持平)")


def compare(current, target):
    delta = D(str(target)) - D(str(current))
    return ("below" if delta > 0 else "above" if delta < 0 else "equal"), float(abs(delta))


def thresholds(packet):
    scenario = packet.get("sensitivity")
    if not scenario:
        return []
    by = {c["field"]: c for c in packet["cards"].values()}
    fin = by.get("financials")
    val = by.get("valuation")
    if not fin or not val or fin["scope"] != val["scope"] or val["period"] != packet["scope"]["day"]:
        raise ValueError("numeric scope mismatch")
    from ..local_research.equity_review import sensitivity

    if scenario != sensitivity(packet["cards"]):
        raise ValueError("numeric scenario changed")
    current = fin["values"].get("ttm.parent_profit")
    out = []
    for pe in (15, 18, 20):
        annual = scenario[f"annual_profit_cny_at_pe_{pe}"]
        q4 = scenario.get(f"q4_required_cny_at_pe_{pe}")
        relation, gap = compare(current, annual) if current is not None else ("unknown", None)
        out.append(
            dict(
                pe=pe,
                annual_cny=annual,
                q4_cny=q4,
                return10_cny=scenario[f"profit_cny_for_10pct_at_pe_{pe}"],
                ttm_cny=current,
                ttm_end=fin["period"],
                ttm_position=relation,
                gap_cny=gap,
            )
        )
    return out


def _read(m):
    v = D(m["n"])
    scale = SCALES[m["u"]]
    return v * scale, D(1).scaleb(v.as_tuple().exponent) * scale


def _matches(m, target):
    if target is None:
        return False
    amount, step = _read(m)
    return (D(str(target)) / step).quantize(D("1"), rounding=ROUND_HALF_UP) * step == amount


def _direction(verb, position):
    if re.fullmatch(DOWN, verb):
        return position == "above"
    if verb == "达到":
        return position in ("below", "equal")
    if re.fullmatch(UP, verb):
        return position == "below" if verb not in ("高于", "超过", "高出", "大于") else position == "above"
    if re.fullmatch(LOW, verb):
        return position == "below"
    return position == "equal"


def premium_fact(packet):
    """Never call a prior matched pair a current quote. Only same-day single ETF."""
    scope = packet["scope"]
    if scope["modules"] != ["etf"] or len(scope["symbols"]) != 1:
        return None
    rows = [
        (ref, c)
        for ref, c in packet["cards"].items()
        if c["field"] == "premium_reference"
        and c["period"] == scope["day"]
        and c["scope"] == scope["symbols"][0]
    ]
    if len(rows) != 1:
        return None
    ref, c = rows[0]
    raw = c["values"]
    close, nav, pct = [raw.get("last_matched." + k) for k in ("close", "unit_nav", "premium_pct")]
    if None in (close, nav, pct):
        return None
    if min(close, nav) <= 0 or abs(100 * (close / nav - 1) - pct) > 1e-7:
        raise ValueError("numeric ETF inconsistent")
    for other in packet["cards"].values():
        key = other["field"]
        if key not in ("price", "nav"):
            continue
        if (
            other["scope"] != c["scope"]
            or other["period"] != c["period"]
            or (
                other["values"].get("close") != close
                if key == "price"
                else other["values"].get("unit_nav") != nav
            )
        ):
            raise ValueError("numeric ETF alignment")
    return dict(ref=ref, day=c["period"], price_vs_nav=compare(close, nav)[0], premium_pct=pct)


def _validate_etf(op, packet):
    fact = premium_fact(packet)
    if not fact:
        return
    position = fact["price_vs_nav"]
    for text in (op.reason, op.falsifier):
        for part in re.split("[，,。；;]", re.sub(r"\s+", "", text)):
            if re.search("若|如果|未来|假设|一旦|转为|回落到|转成|此前|上期|历史|上日", part):
                continue
            part = re.sub(
                r"(?:而非|不是|不构成|并非|没有|不能视为|不能说|不存在)(?:净值|价格)?(?:折价|溢价|折让)",
                "",
                part,
            )
            discount = re.search(
                r"折价(?:买|购|交易|约|为|[0-9])|(?:当前|现为|属于|为|是|存在|获得|额外|形成|处于)(?:场内|明显|净值)?(?:折让|折价)|(?:价格|收盘价|买价|市价)(?:已|明显)?低于(?:单位)?净值",
                part,
            )
            premium = re.search(
                r"溢价(?:买|购|交易|约|为|[0-9])|(?:当前|现为|属于|为|是|存在|获得|额外|形成|处于)(?:场内|明显|净值)?溢价|(?:价格|收盘价|买价|市价)(?:已|明显)?高于(?:单位)?净值",
                part,
            )
            if (discount and position != "below") or (premium and position != "above"):
                raise ValueError("numeric ETF direction reversed")


def validate_numbers(op, packet):
    if packet["scope"]["modules"] == ["etf"]:
        _validate_etf(op, packet)
        return
    rows = thresholds(packet)
    if not rows:
        return
    ttm = rows[0]["ttm_cny"]
    grid = {r["pe"]: r for r in rows}
    for raw in (op.reason, op.falsifier):
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", raw).upper())
        text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
        for sentence in re.split("[。;！!？?\n]", text):
            pe = None
            for part in re.split(
                r"[,，、]|(?<=[元亿万])(?=(?:且|及|而)?(?:Q4|四季度|第四季|全年|年度))", sentence
            ):
                hit = PE.search(part)  # Allow the multiple to precede the profit requirement.
                if hit:
                    pe = int(hit[1] or hit[2])
                amounts = list(AMOUNT.finditer(part))
                demand = re.search("所需|需要|需|门槛|要求", part)
                expected = next((m for m in amounts if demand and m.start() >= demand.end()), None)
                if re.search("Q4|四季度|第四季", part) and not ROLL.search(part):
                    if (
                        pe
                        and re.search("需|门槛|要求", part)
                        and amounts
                        and not re.search("回报|收益率", part)
                    ):
                        if expected and not _matches(expected, grid[pe]["q4_cny"]):
                            raise ValueError("numeric quarter mismatch")
                    continue
                if (
                    pe
                    and re.search("全年|年度", part)
                    and re.search("需|要求|门槛", part)
                    and amounts
                    and not ROLL.search(part)
                ):
                    key = (
                        "return10_cny"
                        if re.search("10%.*(?:回报|收益|涨幅)|(?:回报|收益|涨幅).*10%", sentence)
                        else "annual_cny"
                    )
                    if expected and not _matches(expected, grid[pe][key]):
                        raise ValueError("numeric annual mismatch")
                if not (ROLL.search(part) and re.search("归母|净利|利润|盈利", part)):
                    continue
                if re.search("营收|收入|扣非|合并净利|净利率", part) and not re.search(
                    "归母(?:净利润|利润|净利)(?!率)", part
                ):
                    continue
                movement = MOTION.search(part)
                if not movement:
                    continue
                if part[: movement.start()].endswith(
                    ("未", "未能", "尚未", "没有", "并非", "不再", "不应", "并未")
                ):
                    continue
                if ttm is None:
                    raise ValueError("numeric missing rolling baseline")
                verb = movement[0]
                amount = next((m for m in amounts if m.start() >= movement.end()), None)
                if pe and re.search("还差|缺口|尚差|仍差|高出|尚缺|相差", part):
                    rec = grid[pe]
                    if (verb != "相差" and not _direction(verb, rec["ttm_position"])) or (
                        amount and not _matches(amount, rec["gap_cny"])
                    ):
                        raise ValueError("numeric gap mismatch")
                    continue
                if amount:
                    value, _ = _read(amount)
                    if (
                        pe
                        and re.search("口径|所需|门槛", part)
                        and not _matches(amount, grid[pe]["annual_cny"])
                    ):
                        raise ValueError("numeric multiple mismatch")
                    target = (
                        grid[pe]["annual_cny"] if pe and _matches(amount, grid[pe]["annual_cny"]) else value
                    )
                elif pe and "门槛" in part:
                    target = grid[pe]["annual_cny"]
                else:
                    continue
                if verb == "超过" and re.search("若|如果|未来|将|一旦", part[: movement.start()]):
                    verb = "突破"
                if not _direction(verb, compare(ttm, target)[0]):
                    raise ValueError("numeric direction reversed")
