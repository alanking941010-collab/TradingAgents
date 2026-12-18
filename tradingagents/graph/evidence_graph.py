"""Evidence-only nodes for the regular TradingAgents debate edges. No tools, replay or orders."""

import re
import uuid
from typing import Literal, TypedDict

from langgraph.graph import START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from ..local_research import evidence, feedback
from ..local_research.identity import encoded
from .review_output import cash_facts, invoke_role, validate_text

ROLES = {
    "Market Analyst": "技术分析：关注量价、期限、窗口；没有历史序列就明确不能判断趋势。",
    "Fundamentals Analyst": "基本面：财报、估值、供需或基金净值，区分观察期和入库日。",
    "News Analyst": "新闻核验：只审查有来源的事件；没有事件证据时说明缺口，不虚构事件。",
    "Social Analyst": "情绪审查：缺少同日情绪证据时弃权，不以价格替代社交情绪。",
    "Bull Researcher": "为最有力的正面解释辩护，回应反方与局限。",
    "Bear Researcher": "针对多方逐项指出替代解释与风险。",
    "Research Manager": "比较多空论点，裁决证据是否足够，区分预测和描述。",
    "Trader": "说明什么条件满足才值得继续跟踪，无执行权，不提供订单。",
    "Aggressive Analyst": "检验错失机会的风险，尊重所有反证。",
    "Conservative Analyst": "压力审查：关注误判、滞后与数据缺口。",
    "Neutral Analyst": "核对交易员的假设，比较两方风险并提出复核条件。",
    "Portfolio Manager": "根据研究经理、交易员与三方风控作最终研究判断，保留分歧与证伪条件。",
}
ANALYSTS = ("market", "fundamentals", "news", "social")


class Opinion(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    stance: Literal["POSITIVE", "NEGATIVE", "WATCH", "ABSTAIN"]
    reason: str = Field(min_length=5, max_length=360)
    supports: list[str] = Field(min_length=1, max_length=6)
    constraints: list[str]
    falsifier: str = Field(min_length=5, max_length=250)
    confidence: int = Field(ge=0, le=100)


class ReviewState(TypedDict):
    turns: list[dict]
    investment_debate_state: dict
    risk_debate_state: dict


def check(v, packet):
    if not isinstance(v, Opinion):
        v = Opinion.model_validate(v)
    refs = set(v.supports)
    restrictions = set(v.constraints)
    cards = packet["cards"]
    if (
        not refs <= set(cards)
        or len(refs) != len(v.supports)
        or len(restrictions) != len(v.constraints)
        or any(cards[x]["use"] != "observation" for x in refs)
        or restrictions != set(packet["required_constraints"])
    ):
        raise ValueError("citation or veto violation")
    if any(k not in refs | restrictions for k in re.findall(r"E[0-9a-f]{10}", v.reason + v.falsifier)):
        raise ValueError("unlisted reference")
    if v.reason == v.falsifier:
        raise ValueError("missing independent falsifier")
    validate_text(v, packet)
    return v.model_dump()


def rules(packet):
    banned = [ref for ref, item in packet["cards"].items() if item["use"] == "veto"]
    blockers = list(packet["limits"])
    if banned:
        blockers.append("EXPERIMENT_REJECTED")
    if packet["scope"]["mode"] == "retrospective":
        blockers.append("RETROSPECTIVE_ONLY")
    return dict(blockers=blockers, excluded_signals=banned, execution_allowed=False)


def decide(packet, turns):
    if (
        not turns
        or turns[-1]["role"] != "Portfolio Manager"
        or not set(list(ROLES)[4:]) <= {t["role"] for t in turns}
    ):
        raise ValueError("incomplete panel")
    policy = rules(packet)
    draft = turns[-1]["opinion"]
    result = draft["stance"]
    for t in turns:
        if t["role"] not in ROLES or t["packet_id"] != packet["packet_id"]:
            raise ValueError("packet changed")
        check(t["opinion"], packet)
    if policy["excluded_signals"]:
        result = "NO_SIGNAL"
    elif policy["blockers"]:
        result = "ABSTAIN"
    return dict(
        **policy,
        verified_cash_coverage=cash_facts(packet),
        final_trade_decision=result,
        confidence=draft["confidence"] if not policy["blockers"] else None,
        citations=draft["supports"],
        constraints=draft["constraints"],
        falsifier=draft["falsifier"],
        research_view=draft["reason"] if not policy["blockers"] else None,
        scope="this study only; no order or position sizing",
    )


def prompt(packet, role, turns):
    policy = rules(packet)
    obs = [k for k, c in packet["cards"].items() if c["use"] == "observation"]
    system = (
        "你是投研审查员。只用提供的公开证据，不补行情、事件或预测。返回结构化 Opinion，中文简短说明。"
        "supports 只填 observation 编号，至少一个，不能编造。constraints 必须逐项复制 required_constraints 全部编号，无则空数组。"
        "被否决的假设只能作为反证，不能支持方向；描述性相关不代表因果；回顾数据不证明可成交。"
        "置信度为0至100整数，是本角色判断把握度。缺证据仍引用可见观察说明缺口并 ABSTAIN。falsifier 要可观察、可推翻。"
        "不输出交易指令。上游发言只供质疑，不能作新事实。编号只写在数组中。"
    )
    if "equity" in packet["scope"]["modules"]:
        system += (
            "金额单位元；pct 为百分数、pp 为百分点。quarterly 是最新单季，previous_quarter 是相邻上季，ytd 是年初累计。"
            "profit_bridge 为收入变化乘去年同期归母净利率、本季收入乘净利率变化的机械拆分，不能推断原因。"
            "valuation_history 为不含当日的最多252个历史交易日；peers 是同日同行业剔除本股的宽样本，正倍数、中秩分位，不能当公允估值。"
            "现金流只允许在 supports 引用对应 ref 后，独立成句照抄 verified_cash_coverage 的 text（含句号），或完全省略；禁止另算、改写或与归母利润相除。"
            "若有 sensitivity，它是按市值÷假定PE、10%股价回报及不变股本的条件测算；不是事实、预测或买卖信号。"
            "三季报下的 q4_required 是以全年利润支撑现价所需第四季归母。请针对已给的数字讨论利润率能否延续；不要把有数据的项目说成缺失。"
        )
    info = dict(
        role=role,
        focus=ROLES[role],
        scope=packet["scope"],
        cards=packet["cards"],
        allowed_supports=obs,
        required_constraints=packet["required_constraints"],
        policy=policy,
        prior=[dict(role=t["role"], **t["opinion"]) for t in turns[-12:]],
    )
    if "equity" in packet["scope"]["modules"]:
        info["verified_cash_coverage"] = cash_facts(packet)
    if packet.get("sensitivity"):
        info["sensitivity"] = packet["sensitivity"]
    return [("system", system), ("human", encoded(info).decode())]


def build(setup, packet, analysts, trace, attempts=None):
    if attempts is None:
        attempts = []
    cash_facts(packet)
    if packet["packet_id"] != evidence.checksum({k: v for k, v in packet.items() if k != "packet_id"}):
        raise ValueError("packet changed")
    if not analysts or len(set(analysts)) != len(analysts) or not set(analysts) <= set(ANALYSTS):
        raise ValueError("invalid analysts")
    graph = StateGraph(ReviewState)

    def node(role):
        model = (
            setup.deep_thinking_llm
            if role in ("Research Manager", "Portfolio Manager")
            else setup.quick_thinking_llm
        )

        def invoke(state):
            turns = state["turns"]
            messages = prompt(packet, role, turns)
            opinion, model_name = invoke_role(model, Opinion, check, messages, role, packet, attempts)
            item = dict(role=role, packet_id=packet["packet_id"], model=model_name, opinion=opinion)
            trace.append(item)
            out = dict(turns=[*turns, item])
            if role in ("Bull Researcher", "Bear Researcher"):
                out["investment_debate_state"] = dict(
                    count=state["investment_debate_state"]["count"] + 1, current_response=role
                )
            if role in ("Conservative Analyst", "Neutral Analyst", "Aggressive Analyst"):
                out["risk_debate_state"] = dict(
                    count=state["risk_debate_state"]["count"] + 1, latest_speaker=role
                )
            return out

        return invoke

    order = [k.capitalize() + " Analyst" for k in analysts]
    for role in [*order, *list(ROLES)[4:]]:
        graph.add_node(role, node(role))
    for prior, nxt in zip([START, *order], [*order, "Bull Researcher"]):
        graph.add_edge(prior, nxt)
    setup.connect_decision_edges(graph)
    return graph.compile()


def record(root, entry):
    payload = dict(kind="decision", recorded=feedback.stamp(), run_id=uuid.uuid4().hex, **entry)
    key = feedback.write(root, payload)
    if feedback.read(root, "decision", key) != payload:
        raise OSError("decision archive readback")
    return dict(reference=key, **payload)


def review(
    graph,
    question,
    as_of,
    *,
    archive,
    trade_date=None,
    symbol=None,
    intent="auto",
    task=None,
    alpha=None,
    archive_pin=None,
    experience=None,
    iv_mode="auto",
):
    args = dict(trade_date=trade_date, symbol=symbol, intent=intent, task=task, iv_mode=iv_mode)
    # Never persist private queries, model errors, credential paths or raw feedback notes.
    req = evidence.public_request(question, as_of, **args)
    trace = []
    attempts = []
    packet = None
    stage = "verification"
    root = feedback.folder(archive)
    try:
        packet = evidence.prepare(
            question, as_of, **args, alpha=alpha, archive_pin=archive_pin, experience=experience
        )
        stage = "roles"
        panel = graph.graph_setup.setup_evidence_graph(
            packet, graph.research_analysts, trace, attempts=attempts
        )
        final = panel.invoke(
            dict(turns=[], investment_debate_state={"count": 0}, risk_debate_state={"count": 0}),
            config={"recursion_limit": 100},
        )
        turns = final["turns"]
        stage = "gate"
        decision = decide(packet, turns)
        if not {x.capitalize() + " Analyst" for x in graph.research_analysts} <= {t["role"] for t in turns}:
            raise ValueError("missing analyst")
        if turns != trace:
            raise ValueError("incomplete trace")
        entry = dict(status="REVIEWED", task_id=req["task_id"], packet=packet, turns=turns, decision=decision)
    except Exception as exc:
        entry = dict(
            status="FAILED",
            stage=stage,
            reason=type(exc).__name__,
            task_id=req["task_id"],
            packet=packet,
            turns=trace,
            decision=dict(final_trade_decision="ABSTAIN", execution_allowed=False),
        )
    entry["attempts"] = attempts
    return record(root, entry)
