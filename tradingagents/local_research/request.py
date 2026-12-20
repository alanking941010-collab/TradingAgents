"""Explicit local research requests; no model calls, no network and no database writes."""

import contextlib
import contextvars
import datetime as dt
import re

CST = dt.timezone(dt.timedelta(hours=8))
_SCOPE = contextvars.ContextVar("research_request", default=None)
ALIASES = {
    "沪铜": "CU",
    "铜": "CU",
    "黄金": "AU",
    "沪金": "AU",
    "白银": "AG",
    "沪银": "AG",
    "铸造铝合金": "AD",
    "再生铸造铝合金": "AD",
    "螺纹钢": "RB",
    "热轧卷板": "HC",
    "热卷": "HC",
    "不锈钢": "SS",
    "氧化铝": "AO",
    "铝": "AL",
    "锌": "ZN",
    "镍": "NI",
    "铅": "PB",
    "锡": "SN",
    "生益科技": "600183.SH",
    "东山精密": "002384.SZ",
    "中韩半导体ETF": "513310.SH",
}
METALS = ("CU", "AU", "AG", "AL", "ZN", "NI", "PB", "SN", "AO", "AD", "RB", "HC", "SS")
NAMES = dict(
    COPPER="CU",
    GOLD="AU",
    SILVER="AG",
    ALUMINUM="AL",
    ALUMINIUM="AL",
    ZINC="ZN",
    NICKEL="NI",
    LEAD="PB",
    TIN="SN",
    ALUMINA="AO",
)
FUT = re.compile(r"(CU|AU|AG|AL|ZN|NI|PB|SN|AO|AD|RB|HC|SS)(\d{4})?(?:\.SHF)?")
STOCK = re.compile(r"\d{6}\.(?:SH|SZ|BJ)")


def day(value):
    return (
        dt.date.fromisoformat(str(value)).strftime("%Y%m%d")
        if "-" in str(value)
        else dt.datetime.strptime(str(value), "%Y%m%d").strftime("%Y%m%d")
    )


def clock(value):
    # A bare date is explicitly end-of-day; an intraday cutoff must carry a zone.
    raw = str(value).strip()
    if re.fullmatch(r"\d{4}-?\d{2}-?\d{2}", raw):
        return dt.datetime.strptime(day(raw), "%Y%m%d").replace(tzinfo=CST, hour=23, minute=59, second=59)
    t = dt.datetime.fromisoformat(raw)
    if t.tzinfo is None:
        raise ValueError("as_of requires timezone")
    return t.astimezone(CST).replace(microsecond=0)


def normalize(symbol):
    s = str(symbol).upper().replace(" ", "").strip()
    s = ALIASES.get(s, NAMES.get(s, s))
    f = FUT.fullmatch(s)
    if f:
        if f[2] and not 1 <= int(f[2][-2:]) <= 12:
            raise ValueError("invalid contract month")
        return f[1] + (f[2] + ".SHF" if f[2] else "")
    if STOCK.fullmatch(s) or re.fullmatch("[A-Z]{1,8}", s) or s == "PORTFOLIO":
        return s
    raise ValueError("supply an exact instrument code")


def route(question, as_of, *, symbol=None, trade_date=None, intent="auto", task=None, iv_mode="auto"):
    from .identity import identify

    if task is not None and (not isinstance(task, str) or not task.strip() or len(task) > 200):
        raise ValueError("invalid task label")
    at = clock(as_of)
    cut = at.strftime("%Y%m%d")
    date = day(trade_date) if trade_date else cut
    if date > cut:
        raise ValueError("trade_date exceeds cutoff")
    if intent not in ("auto", "equity", "etf", "commodity", "portfolio", "options", "protection"):
        raise ValueError("invalid intent")
    q = str(question).strip()
    z = re.sub(r"\s+", "", q.upper())
    dates = [
        day(x.replace("/", "-")) for x in re.findall(r"(?<!\d)20\d{2}(?:[-/]\d{2}[-/]\d{2}|\d{4})(?!\d)", q)
    ]
    if (
        len(dates) > 2
        or dates
        and (dates[-1] > cut or dates[0] > dates[-1] or (trade_date and date != dates[-1]))
    ):
        raise ValueError("conflicting research dates")
    if dates:
        date = dates[-1]
    if re.search("昨日|昨天|上周|上个月|上月", z) and not dates and not trade_date:
        raise ValueError("relative date needs an explicit trade_date")
    span = re.search(r"(?:近|过去|最近)([0-9]{1,4})(?:个)?(?:交易日|日|天)", z)
    if span and not 1 <= int(span[1]) <= 750:
        raise ValueError("unsupported observation window")
    holder = bool(re.search("股东持仓|股东持股|十大股东|前十.*股东|流通股东", z))
    personal = bool(re.search("我的|个人账户|信用账户|我的仓位|我的组合", z))
    focus = re.sub(r"(?:不要|只字不提|不查|不看|排除|不含|不考虑|不分析)(?:期权|IV|波动率)", "", z)
    focus = re.sub(r"(?:历史|实现|已实现|实际|期货|标的|价格|收盘|铜价|金价|银价)波动率", "", focus)
    if re.search("背离|未来方向|库存增加|如何理解", focus) and not re.search(
        "期权|IV|隐含|偏度|SKEW|跨式|宽跨|VEGA|隐波", focus
    ):
        focus = focus.replace("波动率", "")
    if re.search("不看期权|不要期权|不考虑期权", z):
        focus = ""
    wants = intent in ("options", "protection") or (
        intent == "auto"
        and bool(
            re.search(
                "期权|隐波|隐含波动率|波动率|偏度|跨式|宽跨|保护翼|GAMMA|VEGA|SKEW|IV(?![A-Z])|VRP", focus
            )
        )
    )
    portfolio = intent in ("portfolio", "protection") or (
        intent == "auto"
        and bool(
            re.search(
                "我的.{0,12}持仓|持仓(?!量|变化|增减|排名)|组合|账户|集中度|敞口|融资负债|净资产|我的仓位|风险贡献|再平衡|融资压力|持仓相关性",
                z,
            )
        )
    )
    for word in (
        "再生铸造铝合金",
        "铸造铝合金",
        "螺纹钢",
        "热轧卷板",
        "热卷",
        "不锈钢",
        "沪铜",
        "沪金",
        "沪银",
        "铜",
        "黄金",
        "白银",
        "氧化铝",
        "铝",
        "锌",
        "镍",
        "铅",
        "锡",
    ):
        q = re.sub(re.escape(word) + r"\s*(?=\d{4}(?!\d))", lambda _: ALIASES[word], q)
    codes = re.findall(
        r"(?<![A-Z0-9])(?:\d{6}\.(?:SH|SZ|BJ)|(?:CU|AU|AG|AL|ZN|NI|PB|SN|AO|AD|RB|HC|SS)(?:\d{4})?(?:\.SHF)?)(?![A-Z0-9.])",
        q.upper(),
    )
    hits = list(dict.fromkeys(normalize(x) for x in codes))
    aliases = []
    left = z
    for word in sorted(ALIASES, key=len, reverse=True):
        if word in left:
            aliases.append(ALIASES[word])
            left = left.replace(word, "")
    # Only an undated Chinese input in an explicitly dated AL cost question is ancillary.
    # Explicit AO codes, directed comparisons and basket requests retain their old routing.
    if (
        len(hits) == 1
        and re.fullmatch(r"AL\d{4}\.SHF", hits[0])
        and "氧化铝" in z
        and re.search("冶炼|电力成本|电价|吨铝成本", z)
        and not re.search("对冲|相关|比较|跨品种|价差|篮子|联动|风险", z)
    ):
        aliases = [x for x in aliases if x != "AO"]
    for x in aliases:
        if not any(k.startswith(x) for k in hits):
            hits.append(x)
    if intent == "auto" and not personal and (holder or len(hits) > 1 or re.search("铜价风险|原料敞口", z)):
        portfolio = False
    joint = None
    if symbol and len(hits) > 1 and normalize(symbol) in hits and not portfolio and intent == "auto":
        symbol = None
    if not portfolio and len(hits) > 1 and not symbol:
        commodities = [k for k in hits if FUT.fullmatch(k)]
        stocks = [k for k in hits if STOCK.fullmatch(k)]
        if (
            len(commodities) == 2
            and len(hits) == 2
            and all(re.fullmatch(r"[A-Z]{2}\d{4}\.SHF", k) for k in hits)
            and hits[0][:2] == hits[1][:2]
            and re.search("价差|跨期|月差|SPREAD", z)
        ):
            joint = "calendar_spread"
        elif stocks and commodities and re.search("成本|风险|传导|敞口|利润|影响|联动|估值|上涨|下跌", z):
            joint = "equity_commodity"
        elif (
            len(commodities) == len(hits)
            and len({k[:2] for k in hits}) > 1
            and re.search("相关|对冲|抵消|比较|风险|联动|美元|利率", z)
        ):
            joint = "metal_basket"
        elif (
            len(stocks) == len(hits) == 2
            and all(k.startswith(("51", "52", "53", "56", "58", "15", "16", "18")) for k in hits)
            and re.search("重合|穿透|对比|比较", z)
        ):
            joint = "fund_overlap"
    if symbol:
        s = normalize(symbol)
        if not portfolio and any(k != s and not (k in METALS and s.startswith(k)) for k in hits):
            raise ValueError("symbol conflict")
    elif joint:
        s = hits[0]
    elif len(hits) == 1:
        s = hits[0]
    elif z in NAMES:
        s = NAMES[z]
    elif re.fullmatch("[A-Z]{1,5}", z) and z not in ("IV", "ETF", "VRP"):
        s = z
    else:
        s = ""
    if (
        FUT.fullmatch(s)
        and intent == "auto"
        and not re.search("我的.{0,12}持仓|我的仓位|组合|账户|净资产|再平衡", z)
    ):
        # Commodity positioning is not an account portfolio request.
        portfolio = False
    if (
        intent == "auto"
        and STOCK.fullmatch(s)
        and s.startswith(("51", "52", "53", "56", "58", "15", "16", "18"))
        and not re.search("我的|账户|组合|净资产|再平衡|融资|我的仓位", z)
    ):
        portfolio = False
    if "再平衡" in z:
        # Only an explicit option hedge on a single futures product can disambiguate this term.
        private = personal or bool(
            re.search(
                r"账户|帐户|组合|持仓(?!量|变化|排名|增减)|仓位|集中度|净资产|权益账户|融资|风险贡献|我的|敞口|保证金余额|PORTFOLIO|ACCOUNT",
                z,
            )
        )
        hedge = re.search(r"对冲|DELTA|Δ", focus)
        if private:
            if intent not in ("auto", "portfolio", "protection"):
                raise ValueError("private rebalancing cannot override account isolation")
            portfolio = True
            joint = None
        elif intent == "auto" and wants and hedge and FUT.fullmatch(s) and len(hits) <= 1 and not joint:
            portfolio = False
    if s == "PORTFOLIO":
        portfolio = True
    if portfolio:
        if intent == "auto" and "波动率" in focus:
            # The risk of a securities portfolio is not an option quote.
            wants = bool(
                re.search("期权|隐波|隐含波动率|偏度|跨式|宽跨|保护翼|GAMMA|VEGA|SKEW|IV(?![A-Z])|VRP", focus)
            )
        s = "PORTFOLIO"
    fut = FUT.fullmatch(s)
    etf = STOCK.fullmatch(s) and s.startswith(("51", "52", "53", "56", "58", "15", "16", "18"))
    primary = "portfolio" if portfolio else "commodity" if fut else "etf" if etf else "equity" if s else ""
    if intent in ("equity", "commodity", "etf") and primary != intent:
        raise ValueError("intent and asset mismatch")
    modules = ([primary] if primary else []) + (["options"] if wants and primary else [])
    if joint:
        modules = list(
            dict.fromkeys(
                (
                    "commodity"
                    if FUT.fullmatch(k)
                    else "etf"
                    if k.startswith(("51", "52", "53", "56", "58", "15", "16", "18"))
                    else "equity"
                )
                for k in hits
            )
        )
        if wants:
            modules.append("options")
    if holder and not portfolio and (primary != "equity" or joint is not None):
        modules = []
        joint = None
    skills = {
        "commodity": ["alan_intelligence_engine", "commodity-crowding-analysis"],
        "equity": ["a-share-fundamental-valuation"],
        "etf": ["a-share-portfolio-review-pipeline"],
        "options": ["options-analytics-core", "independent-research-critic"],
        "portfolio": ["a-share-portfolio-review-pipeline", "investment-hypothesis-review"],
    }
    request = dict(
        task=task,
        schema="research.4a.v1",
        symbol=s,
        question=str(question).strip(),
        modules=modules,
        product=fut[1] if fut else None,
        contract=s if fut and fut[2] else None,
        trade_date=date,
        as_of=at.isoformat(),
        intent=intent,
        skills=list(dict.fromkeys(n for m in modules for n in skills[m])),
        eligibility="stored_version_at_cutoff_not_first_release",
        access="local_only",
    )
    if joint:
        request.update(relation=joint, targets=hits)
    if holder and not portfolio:
        request["subject"] = "float_holders" if "流通" in z else "holders"
    if span and len(dates) == 2:
        raise ValueError("specify either a range or a session count")
    if span:
        request["sessions"] = int(span[1])
    if len(dates) == 2:
        request["start_date"] = dates[0]
    if iv_mode not in ("auto", "review", "strict"):
        raise ValueError("invalid iv_mode")
    if "options" in modules and "commodity" in modules:
        from .iv_verification import select_mode

        if re.search("严格回测|历史回测|回测|point.in.time", q, re.I):
            if iv_mode == "review":
                raise ValueError("backtest cannot use review mode")
            iv_mode = "strict"
        request["iv_mode"], request["as_of"] = select_mode(request, iv_mode)
    request["task_id"] = identify(request)
    return request


@contextlib.contextmanager
def using_request(request):
    token = _SCOPE.set(request)
    try:
        yield request
    finally:
        _SCOPE.reset(token)


def active_request():
    return _SCOPE.get()


def admitted_symbol(symbol):
    """Do not let a follow-up tool switch market or replace an identified month."""
    scope = active_request()
    if scope is None:
        return True
    try:
        code = normalize(symbol)
    except ValueError:
        return False
    return code == scope["symbol"] or bool(scope.get("contract") and code == scope.get("product"))
