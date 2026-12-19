"""Validate panel output before it reaches the next role. No raw provider text in diagnostics."""

import json
import math
import re
import unicodedata
from time import monotonic

from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

MAX_ATTEMPTS = 3
# A role may use the exact verified sentence as an independent, cited statement.
CASH_WORDS = re.compile(
    r"现金(?!分红|股利|回购)|现流|收现|净现比|现净比|经营性?净流|经营流量|(?<![a-z])(?:cfo|ocf)(?![a-z])|cash(?:flow|conversion|cover)|operatingcash|coveragepct|覆盖率",
    re.I,
)


def cash_facts(packet):
    result = []
    for ref, card in packet["cards"].items():
        if card["field"] != "cash_coverage":
            continue
        if not any(
            c["field"] == "financials" and c["scope"] == card["scope"] and c["period"] == card["period"]
            for c in packet["cards"].values()
        ):
            raise ValueError("cash period mismatch")
        v = card["values"]
        profit = v["consolidated_profit_cny"]
        cash = v["operating_cash_cny"]
        ratio = v["coverage_pct"]
        if not (
            profit > 0
            and math.isfinite(cash)
            and math.isfinite(profit)
            and math.isfinite(ratio)
            and math.isclose(100 * cash / profit, ratio, abs_tol=0.00001)
        ):
            raise ValueError("inconsistent cash coverage")
        result.append(
            dict(
                ref=ref,
                symbol=card["scope"],
                period_end=card["period"],
                coverage_pct=ratio,
                basis="TTM: consolidated operating cash / consolidated net profit",
                text=f"{card['scope']} 截至{card['period']}近四季合并经营现金流÷合并净利润＝{ratio:.2f}%。",
            )
        )
    return result


def validate_text(v, packet):
    if "equity" not in packet["scope"]["modules"]:
        return
    approved = {
        unicodedata.normalize("NFKC", item["text"]).rstrip("。")
        for item in cash_facts(packet)
        if item["ref"] in v.supports
    }
    for field in (v.reason, v.falsifier):
        for sentence in re.split(r"[。；;\n]", unicodedata.normalize("NFKC", field)):
            if sentence.strip() in approved:
                continue
            if CASH_WORDS.search(re.sub(r"[\s\u200b_]+", "", sentence)):
                raise ValueError("cash commentary requires verified citation and exact sentence")


def _metadata(raw, event):
    msg = raw.get("raw")
    meta = getattr(msg, "response_metadata", None) or {}
    if not isinstance(meta, dict):
        return
    name = meta.get("model_name") or meta.get("model")
    if isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", name):
        event["model"] = name
    usage = getattr(msg, "usage_metadata", None) or meta.get("token_usage") or {}
    if isinstance(usage, dict):
        for dst, src in [
            ("input_tokens", "prompt_tokens"),
            ("output_tokens", "completion_tokens"),
            ("total_tokens", "total_tokens"),
        ]:
            n = usage.get(dst, usage.get(src))
            if type(n) is int and n >= 0:
                event["usage"][dst] = n


def invoke_role(model, schema, validator, messages, role, packet, attempts):
    runner = model.with_structured_output(schema, include_raw=True)
    work = messages
    for attempt in range(1, MAX_ATTEMPTS + 1):
        started = monotonic()
        event = dict(
            role=role,
            attempt=attempt,
            packet_id=packet["packet_id"],
            model="undisclosed",
            usage={},
            result="provider_error",
        )
        try:
            try:
                raw = runner.invoke(work)
            except (ValidationError, OutputParserException, json.JSONDecodeError):
                # Adapters may throw before returning the include_raw envelope.
                raw = None
            if isinstance(raw, dict):
                _metadata(raw, event)
            if not isinstance(raw, dict) or raw.get("parsing_error") is not None or not raw.get("parsed"):
                event["result"] = "parse"
            else:
                try:
                    opinion = validator(raw["parsed"], packet)
                except ValidationError:
                    event["result"] = "schema"
                except ValueError as exc:
                    # Only fixed reason codes, never user/provider text.
                    if re.fullmatch(r"numeric [a-z ]{1,45}", str(exc)):
                        event["detail"] = str(exc).replace(" ", "_")
                    event["result"] = (
                        "cash_basis"
                        if str(exc).startswith("cash commentary")
                        else "numeric_direction"
                        if str(exc).startswith("numeric")
                        else "citation_or_rule"
                    )
                else:
                    event.update(
                        result="ok", supports=opinion["supports"], constraints=opinion["constraints"]
                    )
                    return opinion, event["model"]
        finally:
            event["elapsed_ms"] = round((monotonic() - started) * 1000)
            attempts.append(event)
        # Do not echo the rejected output. The original packet/role and accepted history are unchanged.
        work = [
            *messages,
            (
                "human",
                "本角色上次未通过 " + event["result"] + "。只重答本角色，严格遵守 Opinion 字段类型及字数。"
                "supports 填1至6个不重复的 allowed_supports 编号；constraints 逐字复制 required_constraints，空则 []。"
                + (
                    "只引用本角色实际使用的编号。窗口或引用错时用对应合约的 contract_rv 编号，金额、期限不确定则仅作定性判断。沪铜仓单单位为吨，IV减历史RV仅是比较，不推断错价。"
                    if "options" in packet["scope"]["modules"]
                    else "编号只写在数组。请省略现金、PE门槛和利润金额，核对方向。ETF价格高于净值是溢价而非折让。"
                )
                + event.get("detail", ""),
            ),
        ]
    raise ValueError("role validation exhausted")
