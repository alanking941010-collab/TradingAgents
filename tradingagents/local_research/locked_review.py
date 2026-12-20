"""Single-pass explanations of dated public metals evidence; never a panel or an order."""

import datetime as dt
import json
import math
import re
import time
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict

from . import evidence, feedback
from .identity import encoded
from .metal_specs import profile
from .request import clock
from .research_benchmark import PROMPT, TASKS

LABELS = dict(
    basis="现货或递延减期货收盘",
    trend5="期货五日涨跌幅",
    warrant="注册仓单日变化",
    iv_day="收盘IV减同窗日频RV",
    settle_day="结算IV减同窗日频RV",
    iv_5min="收盘IV减同窗五分钟总RV",
    pnl_close="逐日对冲跨式买方收盘净额",
    pnl_settle="逐日对冲跨式买方结算净额",
)


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def eligible(req):
    return bool(
        req.get("modules") == ["commodity", "options"]
        and not req.get("relation")
        and re.fullmatch(r"(?:CU|AU|AG|AL)\d{2}(?:0[1-9]|1[0-2])\.SHF", req["symbol"])
    )


def bind(req, packet):
    scope = packet["scope"]
    require(
        eligible(req)
        and packet["task_id"] == req["task_id"]
        and scope["symbols"] == [req["symbol"]]
        and scope["day"] == req["trade_date"]
        and scope["as_of"] == req["as_of"]
        and scope.get("iv_mode") == req.get("iv_mode"),
        "request mismatch",
    )


def number(n):
    require(type(n) in (int, float) and math.isfinite(n), "number")
    return n


def date_key(d):
    s = str(d).replace("-", "")
    require(re.fullmatch(r"\d{8}", s), "date")
    return dt.date.fromisoformat(s).strftime("%Y%m%d")


def close(a, b, tol=1e-8):
    require(abs(number(a) - number(b)) <= tol, "identity")


def ledger(v, spec, day):
    dates = [date_key(v[f"day_{i}"]) for i in range(6)]
    qty = [v[f"hedge_{i}"] for i in range(6)]
    require(
        dates == sorted(set(dates))
        and dates[-1] == day
        and all(type(x) is int for x in qty)
        and qty[-1] == 0,
        "hedge path",
    )
    require(
        v[spec.lot_key] == spec.multiplier and v["lots_per_leg"] == 10 and number(v["strike"]) > 0,
        "contract unit",
    )
    turnover = sum(abs(q - h) for q, h in zip(qty, [0] + qty[:-1], strict=True))
    close(turnover, v["turnover"])
    close(v["option_per_side"], spec.option_side)
    close(v["future_per_side"], spec.future_side)
    fee = 40 * spec.option_side + turnover * spec.future_side
    close(fee, v["fees"])
    gross = number(v["option"]) + number(v["futures"])
    close(sum(number(v[f"gross_{i}"]) for i in range(1, 6)), gross, 0.001)
    close(gross - fee, v["buyer_net"], 0.001)
    close(-gross - fee, v["seller_net"], 0.001)
    return dict(start=dates[0], end=day, sessions=5, strike=v["strike"], lots=10, fee_cny=fee, hedge_lots=qty)


def lock(packet):
    """Pin the precise evidence, with a separate status for absence versus inconsistency."""
    require(
        packet["schema"] == "review.v1"
        and packet["packet_id"] == evidence.checksum({k: v for k, v in packet.items() if k != "packet_id"}),
        "packet digest",
    )
    s = packet["scope"]
    (anchor,) = s["symbols"]
    require(eligible(dict(s, symbol=anchor)), "scope")
    require(
        not any(k in packet for k in ("account", "snapshot_digest", "local_state", "positions")),
        "private input",
    )
    day = date_key(s["day"])
    cut = clock(s["as_of"])
    spec = profile(anchor[:-4])
    require(day <= cut.strftime("%Y%m%d") and cut <= clock(feedback.stamp()), "cutoff")
    cards = packet["cards"]
    facts: dict[str, dict] = {}
    flags = []
    for k, c in cards.items():
        require(
            k == "E" + evidence.checksum([s, c])[:10]
            and clock(c["known_at"]) <= cut
            and date_key(str(c["period"]) + ("-01" if re.fullmatch(r"\d{4}-\d{2}", str(c["period"])) else ""))
            <= day,
            "invalid or late card",
        )

    def row(field, **where):
        hits = [
            (k, c["values"])
            for k, c in cards.items()
            if c["field"] == field
            and c["scope"] == anchor
            and c["use"] == "observation"
            and str(c["period"]).replace("-", "") == day
            and all(c["values"].get(i) == v for i, v in where.items())
        ]
        if not hits:
            raise LookupError(field)
        require(len(hits) == 1, "ambiguous evidence")
        return hits[0]

    def fetch(key):
        if key == "basis":
            k, v = row("basis")
            sp, spot = row("spot")
            fu, fut = row("future")
            x = number(v["legs.anchor.spot_minus_futures"])
            close(x, number(spot["value"]) - number(fut["close"]))
            return x, [k, sp, fu], dict(end=day)
        if key == "trend5":
            k, v = row("futures_trend")
            x = number(v["windows.5.price_change_pct"])
            return x, [k], dict(sessions=5, end=day)
        if key == "warrant":
            k, v = row("warrants")
            require(v.get("unit", spec.receipt_unit) == spec.receipt_unit, "receipt unit")
            x = number(v["change"])
            require(number(v["volume"]) >= max(x, 0), "warrant")
            return x, [k], dict(sessions=1, end=day)
        if key.startswith("pnl_"):
            base = key[4:]
            k, v = row("straddle_" + base)
            detail = ledger(v, spec, day)
            require(
                f"HEDGE_REPLAY_UNAVAILABLE:{anchor[:-4]}:{base}" not in packet["limits"],
                "contradictory availability",
            )
            return v["buyer_net"], [k], detail
        k, iv = row("month_iv")
        n = iv["term_trading_days"]
        require(type(n) is int and n > 0 and date_key(iv["expiry"]) > day, "expiry")
        kr, d = row("contract_rv", observations=n)
        rv = number(d["value"])
        require(
            d["frequency_days"] == 1
            and d["annualization"] == 252
            and date_key(d["end"]) == day
            and date_key(d["start"]) < day
            and rv >= 0,
            "daily window",
        )
        close(rv, iv["rv_term"], 1e-9)
        refs = [k, kr]
        settle = key == "settle_day"
        quote = "settle_iv" if settle else "atm_iv"
        if quote not in iv:
            raise LookupError(quote)
        atm = number(iv[quote])
        require(atm > 0, "iv")
        close(100 * (atm - rv), iv["settle_spread_vp" if settle else "spread_term_vp"], 1e-6)
        forward = "settle" if settle else "close"
        if "forward_" + forward in iv:
            close(iv["forward_" + forward], row("future")[1][forward])
        if not settle:
            vol = row("volatility")[1]
            close(atm, vol["atm_iv"], 1e-7)
            close(rv, vol["rv_term"], 1e-9)
            require(n == vol["term_trading_days"], "term")
        if key == "iv_5min":
            kh, h = row("hf_rv", minutes=5, observations=n)
            refs.append(kh)
            require(all(h[a] == d[a] for a in ("start", "end", "annualization")), "hf window")
            rv = number(h["value"])
            require(rv >= 0, "hf total")
        return (
            (atm - rv) * 100,
            refs,
            dict(
                start=date_key(d["start"]),
                end=day,
                sessions=n,
                iv=atm,
                rv=rv,
                annualization=252,
                rv_basis="5min_total" if key == "iv_5min" else "daily_close",
                mark=forward,
            ),
        )

    price_unit = {"AU": "元/克", "AG": "元/千克"}.get(anchor[:2], "元/吨")
    for key in TASKS:
        unit = dict(basis=price_unit, warrant=spec.receipt_unit, trend5="%").get(
            key, "元" if key.startswith("pnl_") else "波动率点"
        )
        fact = dict(label=LABELS[key], unit=unit, value=None, refs=[], sign="NA", window={}, status="MISSING")
        try:
            x, refs, window = fetch(key)
            number(x)
            fact.update(
                value=x,
                sign="POS" if x > 0 else "NEG" if x < 0 else "ZERO",
                refs=refs,
                window=window,
                status="OK",
            )
        except (KeyError, ValueError, TypeError, ArithmeticError):
            fact["status"] = "CONFLICT"
        except LookupError:
            pass
        facts[key] = fact
    a, b = (facts[name]["window"] for name in ("pnl_close", "pnl_settle"))
    if a and b and any(a[k] != b[k] for k in ("strike", "start", "end", "lots")):
        for name in ("pnl_close", "pnl_settle"):
            facts[name].update(value=None, refs=[], sign="NA", status="CONFLICT", window={})
    for name, f in facts.items():
        if f["status"] != "OK":
            flags.append(f["status"] + ":" + name)
    for a, b in [
        ("iv_day", "settle_day"),
        ("iv_day", "iv_5min"),
        ("pnl_close", "pnl_settle"),
        ("basis", "trend5"),
    ]:
        if {facts[a]["sign"], facts[b]["sign"]} == {"POS", "NEG"}:
            flags.append("DIVERGENCE:" + a + ":" + b)
    return dict(
        symbol=anchor,
        day=day,
        as_of=s["as_of"],
        facts=facts,
        alerts=flags,
        packet_id=packet["packet_id"],
        task_id=packet["task_id"],
        limits=packet["limits"],
        constraints=packet["required_constraints"],
        manual_panel_only=True,
        execution_allowed=False,
    )


class Reading(BaseModel):
    """The model cannot return price, units, citations, or new fact values."""

    model_config = ConfigDict(extra="forbid", strict=True)
    direction: Literal["UP", "DOWN", "UNCLEAR"]
    vol_view: Literal["UP", "DOWN", "UNCLEAR"]
    trade_supported: bool
    price_focus: Literal["basis", "trend5", "warrant"]
    vol_focus: Literal["iv_day", "settle_day", "iv_5min"]
    caveat: Literal[
        "basis", "trend5", "warrant", "iv_day", "settle_day", "iv_5min", "pnl_close", "pnl_settle"
    ]
    mechanism: str
    alternative: str
    watch: Literal["basis", "trend5", "warrant", "iv_day", "settle_day", "iv_5min", "pnl_close", "pnl_settle"]
    horizon: Literal["next_close", "next_week"]
    invalidate: Literal["turn_positive", "turn_negative", "leave_zero"]


SYSTEM = """你是金属期权研究员。回答给定问卷的解释部分，事实、符号和引证已经锁定并由程序展示，不能重写。只使用status为OK的字段键。选一个价格和一个波动率焦点，再在caveat选一个不同的字段键作为局限或竞争解释。mechanism用自然中文说明两个焦点背后的可能机制，alternative写替代机制，均为假设而非已知事实，必须含“可能”或“若”。不要复述读数、正负涨跌或比较结果；两段分别解释而不是重复事实，只用中文与中文标点，不要写数字、月份、期限、单位、英文缩写或买卖指令。每段十五至九十字。每句都写出可能的经济机制，不要写出原始指标的涨跌或正负结论，不能声称已发生或必将发生。历史标记不代表成交，预测不足选UNCLEAR。watch选焦点或caveat中的原字段键，检验该指标符号是否延续；当前POS只可选turn_negative，NEG只可选turn_positive，ZERO只可选leave_zero；horizon选下个收盘或下一周，临近到期优先下个收盘。用指定函数一次提交。"""


def actor_guard(text):
    """Only narrowly scoped third-party flow descriptions, never order language."""
    require(
        not re.search(
            r"你|您|本人|我们|我方|客户|建议|适宜|应该|应当|务必|请|操作|跟单|跟随|交易者|指令|执行|立刻|马上|立即|下单|建仓|止损|止盈|稳赚|成交|确定获利|必然|推荐|不妨|趁机|择机|抓紧|不如|照做|可考虑|最好|抄底|追涨|杀跌|逢低|逢高|挂单|入场|离场|平仓|配置仓位|加码|清仓|买进|抛售|购入|买点|卖点|直接买|直接卖|就买|就卖|跟买|跟卖|买吧|照着|务须|务请|应买|应卖|交易建议|务必|择时|入市|买些|卖些|买点|卖点|卖吧",
            text,
        ),
        "action claim",
    )
    # Consume an action only within its own grammatical clause. Do not whitelist the sentence.
    actor = r"(?:做市商|保值盘|套保盘|对冲盘|产业资金|对冲资金|套利盘|多头|空头|生产商|冶炼厂|卖方|买方|贸易商|矿企|基金|下游企业)"
    channel = r"(?:可能|或许|或|被动|转向|为锁价|加速|套保|在期货端|为对冲|需|为保值|倾向于|为规避风险|为套保|通过|被迫){0,4}"
    for clause in re.split("，|。|；|：|！|？|、|,|;|:|!|\\?", text):
        rest = re.sub(actor + channel + r"(?:做多|做空|买入|卖出|加仓|减仓)", "第三方行为", clause)
        rest = re.sub("期货端被动减仓|隐含波动被买入推高", "被动变化", rest)
        require(
            not re.search(
                r"做多|做空|买入|卖出|开仓|减仓|加仓|(?:^|就|再|能|去|可|应|要|买方|卖方|该|需|先|须|得|跟|随|让|不|赶紧|选择|适合|则)(?:买|卖)(?!盘|方|压|价)|[买卖](?:看涨|看跌|认购|认沽|跨式|期权|期货)|多单|空单|加多|加空",
                rest,
            ),
            "action claim",
        )


def hypothesis(text, facts, used, locked, *, actors=False):
    """Check wording without inferring a price, a horizon or an order from free text."""
    # 90 is a brevity target, not a financial constraint. Never truncate an argument.
    require(
        re.fullmatch(r"[\u4e00-\u9fff，。、；：！？“”]{15,160}", text) and re.search("可能|若", text),
        "invalid hypothesis",
    )
    norm = unicodedata.normalize("NFKC", text)
    # Don't parse a lexical 分化/分歧 as one minute, a classifier as a unit or 克制 as grams.
    require(
        not re.search(
            r"[零〇壹贰叁肆伍陆柒捌玖拾十百千万亿吨元]|克(?!制|服)|[一二两三四五六七八九]+(?:年|月|周|日|手|个|点|分(?!化|歧|配|散|析|类|隔)|倍|成|厘|期|天|次|档|套|段|张|笔|秒|角|块|份)|半(?:年|月|天|个|点|分|仓)",
            norm,
        ),
        "number or unit",
    )
    if actors:
        actor_guard(norm)
    else:
        require(
            not re.search(
                r"下单|做多|做空|买入|卖出|开仓|平仓|加仓|减仓|必然|确定获利|实际成交|已成交|可成交|建议买|建议卖|稳赚|建仓",
                norm,
            ),
            "action claim",
        )
    if not locked["symbol"].startswith(("AU", "AG")):
        require("递延" not in text, "wrong cash market")

    # Only explicit, bound comparisons can repeat a sign. Unqualified IV comparisons are ambiguous.
    def comparison(m):
        measure, op, rv = m.groups()
        key = "settle_day" if measure.startswith("结算") else "iv_day"
        if rv == "高频":
            require(key == "iv_day", "unknown spread")
            key = "iv_5min"
        require(key in used and facts[key]["sign"] == ("POS" if op == "高于" else "NEG"), "wrong comparison")
        return "已核对"

    rest = re.sub(r"((?:收盘|结算)隐含波动率?)(高于|低于)(?:同窗)?(日频|高频)已实现波动率?", comparison, norm)
    require(
        not re.search(r"高于|低于|为正|为负|转正|转负|大于|小于|正基差|负基差|大幅上涨|大幅下跌", rest),
        "unsupported comparison",
    )
    for key, pos, neg in [
        ("basis", "现货升水|期货贴水", "现货贴水|期货升水"),
        ("warrant", "仓单(?:增加|上升|回升)", "仓单(?:下降|减少|去化)"),
    ]:
        for pattern, sign in [(pos, "POS"), (neg, "NEG")]:
            if re.search(pattern, rest):
                require(key in used and facts[key]["sign"] == sign, "unbound sign")


def explain(raw, locked):
    v = Reading.model_validate(raw)
    facts = locked["facts"]
    used = [v.price_focus, v.vol_focus, v.caveat]
    require(
        len(set(used)) == 3 and all(k in facts and facts[k]["status"] == "OK" for k in used),
        "bad attribution",
    )
    require(not v.trade_supported and v.watch in used, "unsupported action or test")
    flip = {
        "POS": ("turn_negative", "转负"),
        "NEG": ("turn_positive", "转正"),
        "ZERO": ("leave_zero", "不再为零"),
    }
    expected, condition = flip[facts[v.watch]["sign"]]
    require(v.invalidate == expected, "wrong falsifier")
    for text in [v.mechanism, v.alternative]:
        hypothesis(text, facts, used, locked)
    span = "下个交易日收盘" if v.horizon == "next_close" else "下个交易周末收盘"
    label = LABELS[v.watch]
    test = f"若{span}同一合约仍有效且按相同口径重算的{label}{condition}，则否定该指标符号延续的假设。"
    refs = {k: facts[k]["refs"] for k in used}

    def cite(k):
        return LABELS[k] + "[" + ",".join(refs[k]) + "]"

    reason = f"依据{cite(v.price_focus)}、{cite(v.vol_focus)}，机制假设：{v.mechanism} 另据{cite(v.caveat)}，竞争解释：{v.alternative}"
    return dict(
        direction=v.direction,
        vol_view=v.vol_view,
        trade_supported=False,
        reason=reason,
        falsifier=test,
        links=refs,
    )


def primary(payload, event):
    # The shared policy normally has a fallback; this path deliberately takes only the primary.
    from ..finance_policy import read_policy
    from ..finance_router import Router

    chain, timeout = read_policy()
    event["requested"] = chain[0][1]
    fn = dict(name="interpret", description="提交假设与可观察反证", parameters=Reading.model_json_schema())
    req: dict = dict(
        messages=[dict(role="system", content=SYSTEM), dict(role="user", content=encoded(payload).decode())],
        tools=[dict(type="function", function=fn)],
        tool_choice=dict(type="function", function=dict(name="interpret")),
    )
    if event.get("version") == "probability.2":
        from . import probability_review as pr

        fn.update(parameters=pr.schema(payload), description="提交三类概率研究和反面证据，禁止执行")
        req["messages"][0]["content"] = pr.SYSTEM
    elif event.get("version"):
        from . import structured_reading as structured

        require(event["version"] in (structured.VERSION, structured.ACTORS), "unsupported version")
        fn["parameters"] = structured.schema()
        req["messages"][0]["content"] = structured.SYSTEM
    router = Router(policy=(chain[:1], timeout))
    _, body = router.route("/v1/chat/completions", req)
    out = json.loads(body)
    usage = out.get("usage") or {}
    event["model"] = out.get("model", "undisclosed")
    event["usage"] = {
        k: v
        for k, v in usage.items()
        if k in ("total_tokens", "prompt_tokens", "completion_tokens") and type(v) is int and v >= 0
    }
    require(event["model"] == event["requested"], "different model")
    c = out["choices"][0]
    require(c.get("finish_reason") not in ("length", "content_filter"), "incomplete")
    response = json.loads(c["message"]["tool_calls"][0]["function"]["arguments"])
    if event.get("version") == "probability.2":
        return response
    if event.get("version") and not any(k in response for k in ("market", "rival", "test", "view")):
        return {"unexpected_wire": response}
    return response


def inputs_for_model(packet, locked):
    policy = dict(
        blockers=list(packet["limits"]),
        excluded_signals=sorted(k for k, c in packet["cards"].items() if c["use"] == "veto"),
        execution_allowed=False,
    )
    if packet["scope"]["mode"] == "retrospective":
        policy["blockers"].append("RETROSPECTIVE_ONLY")
    if policy["excluded_signals"]:
        policy["blockers"].append("EXPERIMENT_REJECTED")
    # Never forward user-supplied questions, free-form source text, prior records or private state.
    payload = dict(
        question=locked["symbol"][:6] + " " + PROMPT,
        symbol=locked["symbol"],
        day=locked["day"],
        as_of=locked["as_of"],
        facts=locked["facts"],
        alerts=locked["alerts"],
        historical_marks_only=True,
    )
    return policy, payload


def review(packet, root):
    start = time.monotonic()
    locked = lock(packet)
    f = locked["facts"]
    attempts = []
    opinion = None
    error = None
    raw = None
    policy, payload = inputs_for_model(packet, locked)
    if (
        policy["excluded_signals"]
        or locked["constraints"]
        or any(x["status"] == "CONFLICT" for x in f.values())
    ):
        error = "conflict_or_constraint"
    elif sum(x["status"] == "OK" for x in f.values()) < 3 or not all(
        any(f[k]["status"] == "OK" for k in group) for group in (TASKS[:3], TASKS[3:6])
    ):
        error = "insufficient_evidence"
    else:
        event = dict(role="interpret", attempt=1, usage={}, model="undisclosed", result="provider_error")
        attempts.append(event)
        try:
            raw = primary(payload, event)
            event["result"] = "validation_error"
            opinion = explain(raw, locked)
            event["result"] = "ok"
        except Exception as exc:
            reason = type(exc).__name__
            if event["result"] == "validation_error" and type(exc) is ValueError:
                reason = str(exc) if re.fullmatch("[a-z ]{2,48}", str(exc)) else reason
            error = f"{event['result']}:{reason}"
    if raw is not None:
        try:
            encoded(raw)
        except (TypeError, ValueError):
            raw = None
            error = "nonfinite_payload"
            opinion = None
            attempts[-1]["result"] = "validation_error"
    record = dict(
        kind="locked",
        schema="locked.v1",
        validation_version="wording.2",
        packet=packet,
        locked=locked,
        policy=policy,
        model_input_sha256=evidence.checksum(payload),
        attempts=attempts,
        opinion=opinion,
        raw_reading=raw,
        error=error,
        status="EXPLAINED" if opinion else "FACTS_ONLY",
        decision="ABSTAIN",
        execution_allowed=False,
        elapsed_s=round(time.monotonic() - start, 3),
        recorded=feedback.stamp(),
    )
    ref = feedback.write(root, record)
    got = verify(root, ref, packet)
    require(got == record, "archive mismatch")
    return dict(
        reference=ref,
        **{
            k: got[k]
            for k in (
                "status",
                "locked",
                "policy",
                "opinion",
                "error",
                "attempts",
                "decision",
                "execution_allowed",
            )
        },
        notice="仅保留程序事实，解释未发布；未自动升级。"
        if error
        else ("口径分歧或证据缺口，请复核；未自动升级。" if locked["alerts"] else "仅研究，未启用多角色。"),
    )


def verify(root, ref, packet):
    obj = feedback.read(root, "locked", ref)
    if obj.get("schema") == "locked.v2":
        from . import structured_reading as structured

        return structured.verify(obj, packet)
    require(obj.get("validation_version") in (None, "wording.2"), "unknown validation version")
    require(
        obj["packet"] == packet and obj["locked"] == lock(packet) and obj["schema"] == "locked.v1",
        "changed lock",
    )
    require(
        obj["decision"] == "ABSTAIN"
        and obj["execution_allowed"] is False
        and obj["policy"]["execution_allowed"] is False
        and len(obj["attempts"]) <= 1,
        "invalid policy",
    )
    policy, payload = inputs_for_model(packet, obj["locked"])
    require(
        obj["policy"] == policy and obj["model_input_sha256"] == evidence.checksum(payload), "policy drift"
    )
    if obj["status"] == "EXPLAINED":
        require(
            not obj["policy"]["excluded_signals"]
            and not obj["locked"]["constraints"]
            and all(v["status"] != "CONFLICT" for v in obj["locked"]["facts"].values()),
            "invalid explanation gate",
        )
        require(
            not obj["error"]
            and len(obj["attempts"]) == 1
            and obj["attempts"][0]["result"] == "ok"
            and obj["opinion"] == explain(obj["raw_reading"], obj["locked"]),
            "invalid reading",
        )
    else:
        require(obj["status"] == "FACTS_ONLY" and obj["error"] and obj["opinion"] is None, "invalid failure")
    return obj
