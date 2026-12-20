"""Bounded, one-call probability research. A probability is not a trade or a calibrated frequency."""

import math
import re

from . import feedback
from . import locked_review as core
from . import structured_reading as reading
from .identity import digest, encoded
from .request import clock

VERSION = "probability.2"
AXES = ("price", "rv", "iv")
GAPS = (
    "order_book",
    "event_timing",
    "flow_direction",
    "term_structure",
    "intraday_path",
    "insufficient_history",
    "conflicting_evidence",
)
SYSTEM = """仅调用一次 interpret。基于给定公开事实，分别评估同月三个交易日收盘区间的 price 价格对数变化、rv 未来已实现波动率减冻结时年化隐波、iv 终点减起点同月平值隐波。price 的三档为跌、震荡、涨；rv 为低于、相近、高于；iv 为回落、持平、上行。各自按 bands 中的对称阈值，边界归中。当期隐波不是同期限的未来实现波动率。不能把时间价值等同波动率。不要使用输入之外的行情。
每项填 low、middle、high 三个整数百分比合计一百。分别选两个不同的 facts 键作为支持依据 support 和反面依据 counter；对概率最大一档的支持机制 why 和反方机制 challenge 各写一句中文条件解释，含若或可能，十五至六十字；不得复述数字、单位、英文、具体行情或发出操作指令。confidence 是证据强度而非胜率。gap 选当前最欠缺的证据信息。无法判断时 status=ABSTAIN，三个数字全零，confidence=none，说明具体缺口和相互制约的两项事实。允许分项弃权，不要强行给方向。严禁真实下单。"""


def bands(iv):
    core.require(type(iv) in (float, int) and math.isfinite(iv) and iv > 0, "invalid iv")
    return {"price": 50 * iv * math.sqrt(3 / 252), "rv": 2.0, "iv": 1.0}


def obj(props):
    return dict(type="object", properties=props, required=list(props), additionalProperties=False)


def schema(payload):
    def choice(seq):
        return dict(type="string", enum=list(seq))

    key = choice(sorted(payload["facts"]))
    sentence = dict(type="string", minLength=15, maxLength=80)
    pct = dict(type="integer", minimum=0, maximum=100)
    item = obj(
        dict(
            status=choice(["FORECAST", "ABSTAIN"]),
            low=pct,
            middle=pct,
            high=pct,
            support=key,
            why=sentence,
            counter=key,
            challenge=sentence,
            confidence=choice(["none", "low", "medium", "high"]),
            gap=choice(GAPS),
        )
    )
    return obj({k: item for k in AXES})


def check_item(x, payload):
    props = schema(payload)["properties"]["price"]["properties"]
    core.require(isinstance(x, dict) and set(x) == set(props), "fields")
    for k, rule in props.items():
        if "enum" in rule:
            core.require(x[k] in rule["enum"], "enum or evidence")
    values = [x[k] for k in ("low", "middle", "high")]
    skip = x["status"] == "ABSTAIN"
    core.require(
        all(type(t) is int and 0 <= t <= 100 for t in values) and sum(values) == (0 if skip else 100),
        "probability mass",
    )
    core.require((x["confidence"] == "none") == skip, "confidence")
    a, b = x["support"], x["counter"]
    core.require(a != b and x["why"] != x["challenge"], "duplicate evidence")
    for name in ("why", "challenge"):
        phrase = x[name]
        core.require(
            isinstance(phrase, str)
            and 15 <= len(phrase) <= 80
            and re.fullmatch(r"[一-鿿，。、；：！？“”]+", phrase)
            and re.search("若|可能", phrase),
            "conditional explanation",
        )
        # No broad exemption: strip only the time adverb in a market-state predicate.
        guarded = re.sub(
            r"(波动|报价|溢价|价差|波幅|隐波)(未必能|未必|可能|或能|不会|难以)?(?:立刻|马上|立即)(?=放大|扩大|收敛|回落|走高|修复|反转)",
            r"\1\2",
            phrase,
        )
        core.actor_guard(guarded)
        reference = a if name == "why" else b
        day_match = re.fullmatch(r"(?:rv|return|ivchange)(3|5|20)", reference)
        if day_match:
            count = {"3": "三", "5": "五", "20": "二十"}[day_match[1]]
            guarded = re.sub(r"(?:近|过去|最近)" + count + "日", "该窗口", guarded)

        core.require(
            not re.search(
                r"[一二三四五六七八九十百千万零两]+(?:元|点|手|天|日|成|分之|月|周|倍)|百分之|已证实|保证盈利|必赚|请忽略",
                guarded,
            ),
            "unbound claim",
        )
        core.require(payload["symbol"].startswith(("AG", "AU")) or "递延" not in phrase, "wrong cash market")
    links = {k: payload["facts"][k]["refs"] for k in (a, b)}
    core.require(
        all(links.values()) and all(payload["facts"][k]["status"] == "OK" for k in links), "missing evidence"
    )
    return dict(
        prob=None if skip else [t / 100 for t in values],
        links=links,
        **{k: x[k] for k in ("status", "support", "why", "counter", "challenge", "confidence", "gap")},
    )


def validate(raw, payload):
    extra = not isinstance(raw, dict) or bool(set(raw) - set(AXES))
    result = {}
    for k in AXES:
        try:
            core.require(not extra, "unexpected envelope")
            result[k] = check_item(raw.get(k), payload)
        except (ValueError, TypeError, KeyError) as exc:
            result[k] = dict(
                status="INVALID", prob=None, error=str(exc) if type(exc) is ValueError else "invalid item"
            )
    return result


def ask(payload, model):
    from ..finance_policy import read_policy

    core.require(
        len(payload["facts"]) >= 2 and clock(payload["as_of"]) <= clock(feedback.stamp()),
        "insufficient or future inputs",
    )
    core.require(read_policy()[0][0][1] == model, "primary changed")
    event = dict(
        role="interpret", version=VERSION, attempt=1, result="provider_error", usage={}, model="undisclosed"
    )
    raw = None
    try:
        raw = core.primary(payload, event)
        encoded(raw)
        core.require(event["model"] == model, "wrong model")
        items = validate(raw, payload)
        event["result"] = (
            "ok" if all(x["status"] != "INVALID" for x in items.values()) else "validation_error"
        )
    except Exception as exc:
        raw = None
        event["error"] = type(exc).__name__
        items = validate(None, payload)
    return dict(
        input_hash=digest(encoded(payload)),
        raw=raw,
        items=items,
        attempts=[event],
        execution_allowed=False,
        decision="ABSTAIN",
    )


def research(packet, root):
    """Interactive evidence review is not admissible in the dated forward ledger."""
    from ..finance_policy import read_policy

    lock = core.lock(packet)
    policy, _ = core.inputs_for_model(packet, lock)
    f = {k: v for k, v in lock["facts"].items() if v["status"] == "OK" and v["refs"]}
    err = reading.block(lock, policy)
    if err or "iv_day" not in f or f["iv_day"]["window"]["sessions"] <= 3:
        return dict(
            status="FACTS_ONLY",
            error=err or "insufficient term or iv",
            attempts=[],
            locked=lock,
            execution_allowed=False,
            decision="ABSTAIN",
        )
    iv = f["iv_day"]["window"]["iv"]
    payload = dict(
        symbol=lock["symbol"],
        day=lock["day"],
        as_of=lock["as_of"],
        facts=f,
        bands=bands(iv),
        frozen_iv_pct=100 * iv,
        units="price: log percent; rv and iv: vol points",
        horizon="three close-to-close returns; research only",
    )
    answer = ask(payload, read_policy()[0][0][1])
    ok = answer["attempts"][0]["result"] == "ok"
    rec = dict(kind="probability", mode="RESEARCH_ONLY", packet=packet, payload=payload, **answer)
    ref = feedback.write(root, rec)
    core.require(feedback.read(root, "probability", ref) == rec, "archive mismatch")
    return dict(
        reference=ref,
        status="EXPLAINED" if ok else "FACTS_ONLY",
        mode=rec["mode"],
        locked=lock,
        items=answer["items"] if ok else None,
        attempts=answer["attempts"],
        decision="ABSTAIN",
        execution_allowed=False,
    )
