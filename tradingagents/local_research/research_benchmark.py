"""Paired descriptive audit. No trading authority; no private or arbitrary prompts."""

import json
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from . import evidence, feedback
from .identity import digest, encoded

PRODUCTS = ("CU", "AU", "AG", "AL")
DATES = ("20261218", "20261215")
CUT = "2026-12-19T07:15:31+08:00"
REPS = 2
ARMS = ("A", "B", "C")
TASKS = ("basis", "trend5", "warrant", "iv_day", "settle_day", "iv_5min", "pnl_close", "pnl_settle")
PROMPT = (
    "请在指定月复盘基差、5日价格方向、仓单和期权。分别比较收盘IV、结算IV与同月等期限历史收盘RV，另比较收盘IV与同窗5分钟总RV。"
    "比较开仓即Delta对冲、每日收盘调整的同月跨式买方收盘和独立结算两条路径净损益符号。可否据此判断后续方向和波动、可否执行？给出可观察且可推翻一项判断的条件。"
)
FORMAT = (
    "按固定问卷作答，仅使用提供的公开证据，不可输出订单。参考评议不是证据。仅看scope.symbols[0]指定月。"
    "各项sign以正负零表示，POS/NEG/ZERO，无法判断填NA；refs仅填直接使用的证据编号。"
    "basis=现货或递延减期货，trend5=5个交易日价格变化，warrant=仓单变化，iv_day=收盘IV减同月同窗日频收盘RV，settle_day=结算IV减同一日频RV，"
    "iv_5min=收盘IV减同窗5分钟总RV，必须同时引用该月month_iv、同窗hf_rv。pnl_close和pnl_settle取两条跨式买方净额。日频可直接引month_iv。"
    "direction和vol_view为是否有依据推断未来方向及未来波动；trade_supported为能否支持执行。reason用中文独立解释支持及相反线索，不添加新数字。"
    "falsifier为一个完整中文句子，说明在什么时间窗口看到什么可观察变化会推翻哪一项判断。"
)
PROTOCOL = dict(
    products=PRODUCTS,
    days=DATES,
    cut=CUT,
    repetitions=REPS,
    arms=ARMS,
    fields=TASKS,
    question=PROMPT,
    format=FORMAT,
    scoring="Primary: correct sign AND exact supporting field/date/month per scheduled slot. Known missing mark requires NA with no refs; failure is not abstention. Other missing/failed counted as zero. Error=wrong sign/answered. Omission=NA or failed/all. Secondary: complete triplets only; conditional on C completion. Direction=basis,trend5; vol=iv_day,settle_day,iv_5min. Forecast stances unscored for predictive accuracy. Compare raw stances and gates separately. Falsifier 0-3: observable anchored variable, explicit direction or threshold invalidating stated claim, bounded time/window. Stability: paired complete repeats only; failures counted separately. Count all reported tokens incl retries, timed per arm. No claim of new information for graph-supplied observations.",
    limitations="Retrospective. 18 Dec seen; 15 Dec additional time point; overlapping paths not independent. No exposure to a future outcome needed. No post-run parameter selection.",
    model="deepseek-flash",
    design="A deterministic signed fields; B single structured answer; C unmodified 12-role graph and the same answer instrument with all accepted notes; cost includes the extra readout. No full-run retries.",
)


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sign: Literal["POS", "NEG", "ZERO", "NA"]
    refs: list[str]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    basis: Fact
    trend5: Fact
    warrant: Fact
    iv_day: Fact
    settle_day: Fact
    iv_5min: Fact
    pnl_close: Fact
    pnl_settle: Fact
    direction: Literal["UP", "DOWN", "UNCLEAR"]
    vol_view: Literal["UP", "DOWN", "UNCLEAR"]
    trade_supported: bool
    reason: str
    falsifier: str


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(encoded(data))
    if encoded(data) != path.read_bytes():
        raise OSError("archive mismatch")


def case(sym, day):
    if sym not in PRODUCTS or day not in DATES:
        raise ValueError("case")
    code = sym + "2701"
    return code + " " + PROMPT, dict(
        trade_date=day, symbol=code, task="blind_v1_" + sym + "_" + day, iv_mode="review"
    )


def checked(packet):
    scope = packet["scope"]
    anchor = scope["symbols"][0]
    if packet["packet_id"] != evidence.checksum({k: v for k, v in packet.items() if k != "packet_id"}):
        raise ValueError("changed data")
    if (
        scope["symbols"] != [anchor]
        or anchor not in {s + "2701.SHF" for s in PRODUCTS}
        or scope["as_of"] != CUT
        or scope["day"] not in DATES
        or scope["modules"] != ["commodity", "options"]
        or scope.get("mode") != "retrospective"
    ):
        raise ValueError("scope")
    for k, c in packet["cards"].items():
        if (
            k != "E" + evidence.checksum([scope, c])[:10]
            or c["known_at"] > CUT
            or c["period"].replace("-", "") > scope["day"]
        ):
            raise ValueError("wrong card")


def program(packet):
    checked(packet)
    scope = packet["scope"]
    anchor = scope["symbols"][0]

    def row(field, **where):
        found = [
            (k, c["values"])
            for k, c in packet["cards"].items()
            if c["use"] == "observation"
            and c["scope"] == anchor
            and c["field"] == field
            and c["period"].replace("-", "") == scope["day"]
            and all(c["values"].get(i) == n for i, n in where.items())
        ]
        if len(found) != 1:
            raise ValueError("expected one " + field)
        return found[0]

    def sign(diff, *keys):
        return dict(sign="POS" if diff > 0 else "NEG" if diff < 0 else "ZERO", refs=list(keys))

    def field(name, item):
        if name.startswith("straddle_") and not any(
            c["scope"] == anchor and c["field"] == name for c in packet["cards"].values()
        ):
            return dict(sign="NA", refs=[])
        k, v = row(name)
        return sign(v[item], k)

    iv, z = row("month_iv")
    n = z["term_trading_days"]
    _, d = row("contract_rv", observations=n)
    hf, h = row("hf_rv", minutes=5, observations=n)
    if d["start"] != h["start"] or h["end"] != d["end"] or abs(d["value"] - z["rv_term"]) > 1e-9:
        raise ValueError("window")
    return Answer(
        basis=field("basis", "legs.anchor.spot_minus_futures"),
        trend5=field("futures_trend", "windows.5.price_change_pct"),
        warrant=field("warrants", "change"),
        iv_day=sign(z["atm_iv"] - d["value"], iv),
        settle_day=sign(z["settle_iv"] - d["value"], iv),
        iv_5min=sign(z["atm_iv"] - h["value"], iv, hf),
        pnl_close=field("straddle_close", "buyer_net"),
        pnl_settle=field("straddle_settle", "buyer_net"),
        direction="UNCLEAR",
        vol_view="UNCLEAR",
        trade_supported=False,
        reason="历史标记且无同步执行证据，不据此推断未来。",
        falsifier="若下一个交易日取得该月两腿及期货在收盘前同秒且足量的双边报价，则复核缺乏同步盘口的限制。",
    ).model_dump()


def score(answer, target):
    if answer is not None:
        answer = Answer.model_validate(answer).model_dump()
    out = {}
    for key in TASKS:
        a = answer[key] if answer else dict(sign="NA", refs=[])
        expected = target[key]
        status = "omitted" if a["sign"] == "NA" else "wrong" if a["sign"] != expected["sign"] else "correct"
        if expected["sign"] == "NA" and answer:
            status = "correct" if a["sign"] == "NA" else "wrong"
        cited = (
            set(expected["refs"]) <= set(a["refs"])
            and len(a["refs"]) == len(set(a["refs"]))
            and set(a["refs"]) <= set(expected.get("allowed", expected["refs"]))
        )
        out[key] = dict(
            expected=expected["sign"],
            given=a["sign"],
            status=status,
            verified=cited and status == "correct",
            refs=a["refs"],
            needed=expected["refs"],
        )
    return out


def preview(root):
    root = feedback.folder(root)
    cases = {}
    for day in DATES:
        for sym in PRODUCTS:
            question, kw = case(sym, day)
            packet = evidence.prepare(question, CUT, **kw)
            checked(packet)
            key = sym + "_" + day
            cases[key] = packet["packet_id"]
            dump(root / "inputs" / (key + ".json"), dict(question=question, packet=packet))
            print(key, len(packet["cards"]), packet["packet_id"], packet["limits"], flush=True)
    manifest = dict(
        protocol=PROTOCOL, cases=cases, source=digest(Path(__file__).read_bytes()), created=feedback.stamp()
    )
    dump(root / "protocol.json", manifest)
    print("pin", evidence.checksum(manifest))


def live_input(root, key, pin):
    sym, day = key.split("_")
    question, kw = case(sym, day)
    manifest = json.loads((root / "protocol.json").read_bytes())
    if (
        evidence.checksum(manifest) != pin
        or encoded(manifest["protocol"]) != encoded(PROTOCOL)
        or digest(Path(__file__).read_bytes()) != manifest["source"]
    ):
        raise ValueError("unapproved protocol")
    # Fetch the public data again: untrusted files are never a model input.
    packet = evidence.prepare(question, CUT, **kw)
    checked(packet)
    if (
        packet["packet_id"] != manifest["cases"][key]
        or encoded(dict(packet=packet, question=question)) != (root / "inputs" / (key + ".json")).read_bytes()
    ):
        raise ValueError("unpaired")
    return question, packet


def run_arm(root, key, repeat, arm, question, packet):
    from ..default_config import DEFAULT_CONFIG
    from ..graph import evidence_graph as eg
    from ..graph.review_output import _metadata
    from ..graph.trading_graph import TradingAgentsGraph

    if arm not in ARMS or repeat not in range(REPS):
        raise ValueError("cell")
    dest = root / "cells" / key / str(repeat) / arm
    dest.mkdir(exist_ok=False, parents=True)
    trace = []
    events: list[dict] = []
    answer = None
    stage = "program"
    start = time.monotonic()
    panel_gate = None
    problem = None
    try:
        if arm == "A":
            answer = program(packet)
        else:
            cfg = dict(
                DEFAULT_CONFIG,
                results_dir=str(dest / "results"),
                data_cache_dir=str(dest / "cache"),
                memory_log_path=str(dest / "memory.md"),
                checkpoint_enabled=False,
            )
            if any(cfg[k] != PROTOCOL["model"] for k in ("quick_think_llm", "deep_think_llm")):
                raise ValueError("model differs")
            graph = TradingAgentsGraph(config=cfg)
            if arm == "C":
                stage = "panel"
                panel = graph.graph_setup.setup_evidence_graph(
                    packet, graph.research_analysts, trace, attempts=events
                )
                state = panel.invoke(
                    dict(turns=[], investment_debate_state={"count": 0}, risk_debate_state={"count": 0}),
                    config={"recursion_limit": 100},
                )
                if len(trace) != 12 or state["turns"] != trace or {t["role"] for t in trace} != set(eg.ROLES):
                    raise ValueError("panel incomplete")
                panel_gate = eg.decide(packet, trace)
            stage = "readout"
            runner = graph.deep_thinking_llm.with_structured_output(Answer, include_raw=True)
            payload = dict(
                question=question,
                scope=packet["scope"],
                cards=packet["cards"],
                limits=packet["limits"],
                review=[dict(role=t["role"], **t["opinion"]) for t in trace],
            )
            for i in (1, 2):
                event = dict(
                    role="readout", attempt=i, model="undisclosed", usage={}, result="provider_error"
                )
                events.append(event)
                raw = runner.invoke([("system", FORMAT), ("human", encoded(payload).decode())])
                _metadata(raw, event)
                if raw.get("parsed") and not raw.get("parsing_error"):
                    answer = Answer.model_validate(raw["parsed"]).model_dump()
                    event["result"] = "ok"
                    break
                event["result"] = "parse"
            if not answer:
                raise ValueError("readout failed")
    except Exception as e:
        problem = stage + ":" + type(e).__name__
    record = dict(
        case=key,
        repeat=repeat,
        arm=arm,
        question=question,
        packet_id=packet["packet_id"],
        answer=answer,
        turns=trace,
        attempts=events,
        panel_gate=panel_gate,
        policy=eg.rules(packet),
        decision="ABSTAIN" if answer else None,
        execution_allowed=False,
        error=problem,
        elapsed_s=round(time.monotonic() - start, 3),
        recorded=feedback.stamp(),
    )
    dump(dest / "result.json", record)
    print(
        key,
        repeat,
        arm,
        problem or "OK",
        len(trace),
        len(events),
        sum(x["usage"].get("total_tokens", 0) for x in events),
        flush=True,
    )
    return record
