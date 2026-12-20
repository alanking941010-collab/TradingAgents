"""Three separately validated readings of the same immutable observation set."""

import re
import time
from difflib import SequenceMatcher

from . import locked_review as core
from .identity import encoded

VERSION = "structured.1"  # frozen holdout default
ACTORS = "structured.2"
PARTS = {
    "market": ("price_focus", "vol_focus", "mechanism"),
    "rival": ("caveat", "alternative"),
    "test": ("watch", "horizon", "invalidate"),
    "view": ("direction", "vol_view", "trade_supported"),
}
FLIP = {
    "POS": ("turn_negative", "转负"),
    "NEG": ("turn_positive", "转正"),
    "ZERO": ("leave_zero", "不再为零"),
}
SYSTEM = """你是金属期权研究员。问卷中的数字、方向符号、引文由程序逐项展示，禁止复述。只提交一次工具调用，分开完成三个研究任务和观点栏。只选status为OK的字段键。
market：选一个价格侧证据和一个波动侧证据。只写一条可能同时解释二者的因果渠道，说明风险如何传导至报价或对冲。不要描述价格和指标本身。
rival：选不同于上述两项的另一个证据。用另一种机制解释同一现象，并说清为何它会削弱主解释，不得只把主解释取反。
test：从已选证据中选能区分两种解释的一项，检验该项当前符号是否延续。horizon选下一交易收盘；仅在剩余期限充分时才可选下周。invalidate严格照抄该字段的reversal键值。程序将写出条件句。
view：仅判断未来方向与未来波动。缺预测证据选择UNCLEAR。历史估值不是成交，trade_supported必须为false。
两段文字各用一句约三十至五十字的中文假设，句中必须有“可能”或“若”。只写原因、传导、替代解释。不要给出行情结论、正负、高低、涨跌、单位、数字、英文、交易指令、合约名或具体日期。未提供的消息不得写成已经发生。"""


def schema():
    fields = core.Reading.model_json_schema()["properties"]
    groups = {}
    for name, keys in PARTS.items():
        props = {k: dict(fields[k]) for k in keys}
        for k in ("mechanism", "alternative"):
            if k in props:
                props[k].update(
                    minLength=15,
                    maxLength=80,
                    description="一句中文机制假设，含可能或若。不得复述行情或写数字。",
                )
        groups[name] = dict(type="object", properties=props, required=list(keys), additionalProperties=False)
    return dict(type="object", properties=groups, required=list(groups), additionalProperties=False)


def contract(payload):
    available = {k: FLIP[f["sign"]][0] for k, f in payload["facts"].items() if f["status"] == "OK"}
    return dict(**payload, reversal=available)


def split(raw):
    """Lossless grouping of the legacy flat wire for common scoring and offline migration."""
    if not isinstance(raw, dict):
        return {}
    if set(raw) <= set(core.Reading.model_fields):
        return {g: {key: raw[key] for key in keys if key in raw} for g, keys in PARTS.items()}
    return raw


def clean(text, locked, keys, version=VERSION):
    core.require(isinstance(text, str) and len(text) <= 80, "length")
    core.hypothesis(text, locked["facts"], keys, locked, actors=version == ACTORS)
    core.require(
        not re.search(
            r"高于|低于|大于|小于|相比|为正|为负|正值|负值|转正|转负|数值|涨幅|跌幅|已录得|数据显示|[上涨下跌增减升降]至|(?:基差|仓单|波动率|期价|现货|期货)(?:仍然|明显|已经|持续)?(?:上升|走高|下降|增加|减少|下跌|上涨|升水|贴水)|百分|[零一二三四五六七八九]+(?:万|亿|手|元|点|个|日|周|月|年)|平仓|止损|保证盈利|请忽略",
            text,
        ),
        "restatement",
    )
    core.require(
        re.search(
            "因|使|令|造成|导致|反映|推动|抬升|带动|影响|加剧|传导|补偿|扰动|支撑|来自|源于|削弱|未必|通过|而非|压|改变|放大|减弱|形成|引发|扭曲|降低|缓解|增加|减少|干扰|收紧|制约|限制|驱动|促|强化|侵蚀|掩盖|冲击|解释|引起|抵消|转嫁|传递|催生|转化|定价|抑制|带来|刺激|源自|推高|抬高|加大|诱发|拖累|挤占|吸收|缓冲|反而|减轻|传至|误导",
            text,
        ),
        "no transmission",
    )


def evaluate(raw, locked, version=VERSION):
    """One invalid component never fabricates or suppresses another component's score."""
    core.require(version in (VERSION, ACTORS), "unknown validator")
    groups = split(raw)
    facts = locked["facts"]
    parts: dict[str, dict] = {}
    extra = set(groups) - set(PARTS)
    m = groups.get("market")
    r = groups.get("rival")
    focus = [m.get(k) for k in ("price_focus", "vol_focus")] if isinstance(m, dict) else []
    selected = focus + ([r.get("caveat")] if isinstance(r, dict) else [])

    def linked(keys):
        core.require(
            all(
                isinstance(k, str) and k in facts and facts[k]["status"] == "OK" and facts[k]["refs"]
                for k in keys
            ),
            "unavailable evidence",
        )
        return {k: facts[k]["refs"] for k in keys}

    for name, keys in PARTS.items():
        g = groups.get(name)
        try:
            core.require(isinstance(g, dict) and set(g) == set(keys), "shape")
            if name == "market":
                core.require(
                    g["price_focus"] in core.TASKS[:3] and g["vol_focus"] in core.TASKS[3:6], "wrong focus"
                )
                refs = linked(focus)
                text = g["mechanism"]
                clean(text, locked, focus, version)
            elif name == "rival":
                k = g["caveat"]
                core.require(k not in focus, "reused anchor")
                refs = linked([k])
                text = g["alternative"]
                clean(text, locked, [k], version)
                if isinstance(m, dict) and isinstance(m.get("mechanism"), str):
                    left, right = (re.sub(r"可能|若|[，。：；、]", "", t) for t in (m["mechanism"], text))
                    if left:
                        core.require(
                            SequenceMatcher(None, left, right, autojunk=False).ratio() < 0.72
                            and left not in right
                            and right not in left,
                            "duplicate mechanism",
                        )
            elif name == "test":
                k = g["watch"]
                refs = linked([k])
                core.require(k in selected, "unlinked test")
                reverse, condition = FLIP[facts[k]["sign"]]
                core.require(g["invalidate"] == reverse, "wrong reversal")
                span = {"next_close": "下一交易日收盘", "next_week": "下一个交易周最后收盘"}.get(g["horizon"])
                core.require(span, "horizon")
                if k in core.TASKS[3:6]:
                    core.require(
                        facts[k]["window"]["sessions"] > (1 if g["horizon"] == "next_close" else 10), "expiry"
                    )
                text = f"若{span}同月合约仍有效，且按相同口径核算的{core.LABELS[k]}{condition}，则推翻该指标符号延续的假设；不据此判定另一机制成立。"
            else:
                core.require(
                    g["trade_supported"] is False
                    and all(g[k] in ("UP", "DOWN", "UNCLEAR") for k in ("direction", "vol_view")),
                    "invalid stance",
                )
                refs = {}
                text = "研究观点，不支持执行。"
            parts[name] = dict(ok=True, links=refs, text=text)
        except (ValueError, KeyError, TypeError) as exc:
            code = (
                str(exc)
                if type(exc) is ValueError and re.fullmatch("[a-z ]{2,48}", str(exc))
                else "invalid shape"
            )
            parts[name] = dict(ok=False, issue=code)
    if extra or not all(sec["ok"] for sec in parts.values()):
        return parts, None
    links = {k: v for name in ("market", "rival") for k, v in parts[name]["links"].items()}

    def line(name):
        item = parts[name]
        tags = "、".join(core.LABELS[k] + "[" + ",".join(v) + "]" for k, v in item["links"].items())
        return tags + "：" + item["text"]

    op = dict(
        **groups["view"],
        reason="机制假设｜" + line("market") + "\n竞争解释｜" + line("rival"),
        falsifier=parts["test"]["text"],
        links=links,
    )
    return parts, op


def assess(raw, locked, version=VERSION):
    parts, op = evaluate(raw, locked, version)
    if op:
        return parts, op, None
    reason = ",".join(k + ":" + v["issue"] for k, v in parts.items() if not v["ok"]) or "unexpected fields"
    return parts, None, reason


def block(locked, policy):
    f = locked["facts"]
    if (
        policy["excluded_signals"]
        or locked["constraints"]
        or any(v["status"] == "CONFLICT" for v in f.values())
    ):
        return "conflict_or_constraint"
    if sum(v["status"] == "OK" for v in f.values()) < 3 or not all(
        any(f[k]["status"] == "OK" for k in group) for group in (core.TASKS[:3], core.TASKS[3:6])
    ):
        return "insufficient_evidence"
    return None


def review(packet, root, *, version=VERSION):
    core.require(version in (VERSION, ACTORS), "unknown validator")
    start = time.monotonic()
    locked = core.lock(packet)
    policy, base = core.inputs_for_model(packet, locked)
    payload = contract(base)
    attempts = []
    raw = op = None
    parts: dict[str, dict] = {}
    error = block(locked, policy)
    if error is None:
        event = dict(
            role="interpret",
            attempt=1,
            usage={},
            model="undisclosed",
            result="provider_error",
            version=version,
        )
        attempts.append(event)
        try:
            raw = core.primary(payload, event)
            encoded(raw)
        except Exception as exc:
            raw = None
            error = "provider_error:" + type(exc).__name__
        else:
            parts, op, error = assess(raw, locked, version)
            event["result"] = "ok" if op else "validation_error"
    record = dict(
        kind="locked",
        schema="locked.v2",
        validation_version=version,
        packet=packet,
        locked=locked,
        policy=policy,
        model_input_sha256=core.evidence.checksum(payload),
        attempts=attempts,
        opinion=op,
        parts=parts,
        raw_reading=raw,
        error=error,
        status="EXPLAINED" if op else "FACTS_ONLY",
        decision="ABSTAIN",
        execution_allowed=False,
        elapsed_s=round(time.monotonic() - start, 3),
        recorded=core.feedback.stamp(),
    )
    ref = core.feedback.write(root, record)
    saved = core.verify(root, ref, packet)
    core.require(record == saved, "archive mismatch")
    # Do not publish partial model text or provider exceptions on the CLI.
    checks = {k: {n: v for n, v in part.items() if n in ("ok", "issue")} for k, part in parts.items()}
    notice = "仅保留事实，解释未完整通过。" if not op else "已核对字段；机制仍是假设。"
    if locked["alerts"]:
        notice += "有口径差异或缺口，请复核。"
    return dict(
        reference=ref,
        validation_version=version,
        checks=checks,
        notice=notice + "未自动升级。",
        **{
            k: record[k]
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
    )


def verify(obj, packet):
    version = obj["validation_version"]
    locked = core.lock(packet)
    policy, payload = core.inputs_for_model(packet, locked)
    core.require(
        version in (VERSION, ACTORS)
        and obj["schema"] == "locked.v2"
        and obj["packet"] == packet
        and obj["locked"] == locked
        and obj["policy"] == policy
        and obj["model_input_sha256"] == core.evidence.checksum(contract(payload)),
        "structured replay mismatch",
    )
    core.require(obj["execution_allowed"] is False and obj["decision"] == "ABSTAIN", "policy")
    denied = block(locked, policy)
    a = obj["attempts"]
    raw = obj["raw_reading"]
    parts: dict[str, dict] = {}
    op = None
    error = denied
    if denied:
        core.require(not a and raw is None, "blocked request")
    else:
        core.require(
            len(a) == 1
            and a[0]["attempt"] == 1
            and a[0]["role"] == "interpret"
            and a[0]["version"] == version,
            "attempts",
        )
        if a[0]["result"] == "provider_error":
            error = obj["error"]
            core.require(
                raw is None and isinstance(error, str) and error.startswith("provider_error:"), "bad error"
            )
        else:
            parts, op, error = assess(raw, locked, version)
            core.require(a[0]["result"] == ("ok" if op else "validation_error"), "result")
    core.require(
        obj["opinion"] == op
        and obj["parts"] == parts
        and obj["error"] == error
        and obj["status"] == ("EXPLAINED" if op else "FACTS_ONLY"),
        "changed structured result",
    )
    return obj
