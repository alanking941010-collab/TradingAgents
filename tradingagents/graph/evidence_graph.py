"""Evidence-only nodes for the regular TradingAgents debate edges. No tools, replay or orders."""

import re
import uuid
from typing import Literal, TypedDict

from langgraph.graph import START, StateGraph
from pydantic import BaseModel, ConfigDict, Field

from ..local_research import evidence, feedback
from ..local_research.identity import encoded
from .review_context import compact, require_visible, role_cards, routed
from .review_numbers import premium_fact, thresholds, validate_numbers
from .review_output import cash_facts, invoke_role, validate_text
from .review_quality_gate import HINTS, assignment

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
    validate_numbers(v, packet)
    from .volatility_review import validate_volatility

    validate_volatility(v, packet)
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
    from .volatility_review import verified

    policy = rules(packet)
    draft = turns[-1]["opinion"]
    result = draft["stance"]
    for t in turns:
        if t["role"] not in ROLES or t["packet_id"] != packet["packet_id"]:
            raise ValueError("packet changed")
        checked = check(t["opinion"], packet)
        require_visible(checked, packet, t["role"])
    if policy["excluded_signals"]:
        result = "NO_SIGNAL"
    elif policy["blockers"]:
        result = "ABSTAIN"
    return dict(
        **policy,
        **({"verified_volatility": verified(packet)} if "options" in packet["scope"]["modules"] else {}),
        verified_cash_coverage=cash_facts(packet),
        verified_thresholds=thresholds(packet),
        verified_premium=premium_fact(packet),
        final_trade_decision=result,
        confidence=draft["confidence"] if not policy["blockers"] else None,
        citations=draft["supports"],
        constraints=draft["constraints"],
        falsifier=draft["falsifier"],
        research_view=draft["reason"] if not policy["blockers"] else None,
        scope="this study only; no order or position sizing",
    )


def _prior(role, turns):
    """All positions remain visible; send full arguments only across decision dependencies."""
    if role == "Portfolio Manager":
        relevant = {
            "Research Manager",
            "Trader",
            "Neutral Analyst",
            "Conservative Analyst",
            "Aggressive Analyst",
        }
    elif role in ("Research Manager", "Trader"):
        relevant = {"Bull Researcher", "Bear Researcher", "Research Manager"}
    elif role in ("Aggressive Analyst", "Neutral Analyst", "Conservative Analyst"):
        relevant = {"Trader", "Research Manager"}
    elif role == "Bear Researcher":
        relevant = {"Bull Researcher", "Fundamentals Analyst"}
    elif role == "Bull Researcher":
        relevant = {"Fundamentals Analyst", "Market Analyst"}
    else:
        relevant = set()
    result = []
    seen = {}
    for t in turns:
        v = t["opinion"]
        name = t["role"]
        row = {"role": name, "stance": v["stance"]}
        if name in relevant or v["stance"] in ("NEGATIVE", "POSITIVE"):
            for k in ("reason", "falsifier"):
                if v[k] in seen:
                    row[k + "_ref"] = seen[v[k]]
                else:
                    row[k] = v[k]
                    seen[v[k]] = f"{len(result)}.{k}"
        result.append(row)
    return result


def prompt(packet, role, turns):
    policy = rules(packet)
    visible = role_cards(packet, role)
    obs = [k for k, c in visible.items() if c["use"] == "observation"]
    if routed(packet):
        obs.sort()
    system = (
        "你是投研审查员。只用提供的公开证据，不补行情、事件或预测。返回结构化 Opinion，中文简短说明。"
        "supports 只填 observation 编号，至少一个，不能编造。constraints 必须逐项复制 required_constraints 全部编号，无则空数组。"
        "被否决的假设只能作为反证，不能支持方向；描述性相关不代表因果；回顾数据不证明可成交。"
        "置信度为0至100整数，是本角色判断把握度。缺证据仍引用可见观察说明缺口并 ABSTAIN。falsifier 要可观察、可推翻。"
        "不输出交易指令。上游发言仅供质疑，编号只写数组。理由约80字，反证约35字，只引用1至3条直接用到的证据。"
    )
    if "equity" in packet["scope"]["modules"]:
        system += (
            "金额元；pct百分数，pp百分点；quarterly单季，previous_quarter上季，ytd累计。"
            "profit_bridge是同比机械拆分，不推断原因。估值分位为此前最多252日或同日剔除本股的行业宽样本（正倍数，中秩）。"
            "现金指标和估值门槛由程序单列，正文请省略这两类数字；引用现金须带对应ref并独立照抄已核验原句。"
            "sensitivity仅是假定PE、不变股本下的条件测算，非预测。TTM不是全年或四季度。"
            "证伪优先用实际可观察的单季毛利率、营收或归母增速，不得把已低于的门槛说成未来跌破。"
        )
    if "etf" in packet["scope"]["modules"]:
        system += (
            "折溢价只认相同行情日的收盘价与单位净值；last_matched 的 period 若不是 day，只是旧参考。"
            "prior_median_pct 是行情日之前最多20个同日配对的中位数。净值可见时间晚于收盘，不能据此推断盘中套利。"
            "不要猜测申赎、持仓或具体替代品。区分场内价格和净值变化。"
        )
    fields = {c["field"] for c in visible.values()}
    joint = {"commodity", "options"} <= set(packet["scope"]["modules"])
    duties = {}
    aluminum = routed(packet) and packet["scope"]["symbols"][0].startswith("AL")
    if aluminum:
        system += (
            "沪铝指定月，价元每吨，每手五吨。长江均价减所选期货收盘是参考基差，上海升贴水为另一序列。"
            "al_inputs 为铝和氧化铝同月期货收盘，不是采购成本。无铝厂电价、阳极及完整成本，情景仅作敏感性，不得报告实际利润。"
            "al_social 是社会库存，weekly_stock 是交易所周库存，warrants 是注册仓单，单位吨。三者时间与覆盖不同，有交叠，不能相加相抵。"
            "al_output 是历史原铝产量估计，不能推断当期。al_export 是出口，al_pmi 是制造业月度景气，不代表国内消费。"
        )
    silver = routed(packet) and packet["scope"]["symbols"][0].startswith("AG")
    if silver:
        system += (
            "研究指定沪银月，仅称该合约，禁止主力、主连。人民币元/千克，每手十五千克。spot 为上金所递延代理，并非即期，basis 是递延减该月期货收盘。"
            "仓单千克，不能代替周库存；仓单变化只比较一日。silver_lbma 为美元每盎司，silver_slv 为基金持银吨数，单点不判断流向。"
            "silver_fit 是同交割月相邻收盘对数收益回归，au、cu、both 为沪金单因子、沪铜单因子及联合解释度，小数；early、late 分半，trim 剔除最大绝对银收益。"
            "silver_pmi 为中国制造业月度景气。没有直接工业用银量；不能把铜价联动或回归解释成实体需求和因果。"
        )
    gold = routed(packet) and packet["scope"]["symbols"][0].startswith("AU")
    if gold:
        system += (
            "研究固定沪金月。期货与上金所现货元/克，每手1000克。仓单及周库存用千克，不用铜口径，不能加总。"
            "LBMA为伦敦PM定盘，COMEX为同交割月期货结算，美元/金衡盎司，和人民币汇率、沪金非同步。"
            "DFII10实际利率，DTWEXBGS广义美元，DEXCHUS人民币/美元，VIXCLS风险代理；GLD持金为吨，COT为非商业仓位手数。"
            "gold_fit为四因子样本内回归，同日same与取严格此前共同观察日prior使用相同收益，r2/adj为小数，不是当日归因或预测。"
            "不得把残差或代理视作避险需求。known_at是可见时间，不等于发布日期。除指定原句外只做定性推论，不另写数字。"
            "理由和反证均受校验；无新闻或社交直接证据则相应角色弃权。"
        )
    if joint:
        system += "固定交割月；前20席多减空是手，非客户持仓。无同步盘口不得声称可成交。"
        if not gold and not silver:
            system += "仓单及周库存分日期、单位吨。"
        if "warrants" in fields:
            system += "warrants.volume是期末仓单余额，change是净变化，均不能推出注销量。周库存和仓单按各自period陈述。"
        if "supply_demand" in fields and packet["scope"]["symbols"][0].startswith("CU"):
            system += "ICSG refined_balance 与 sa_refined_balance 单位千吨，负缺口正盈余，除以10得万吨。"
        if fields & {"contract_rv", "volatility", "month_iv", "hf_rv"}:
            system += (
                "contract_rv 仅为同月日频收盘收益样本标准差，结算IV也对比收盘RV，hf_rv 是分钟总方差年化；observations 为交易日数，iv 和 value 为小数。"
                "按 verified_volatility 的 symbol、iv_basis 核对。IV−RV 点差仅描述与同窗历史RV的关系，不能据此推测错价、盈亏或趋势。"
                "正文和反证优先定性，不重复数表。写RV数值须写明合约、窗口和频率并引用相应RV卡。"
            )
        if fields & {"straddle_close", "straddle_settle"}:
            system += "跨式为一次历史路径的收盘和结算标记，开仓及每日收盘整数手期货对冲，最后清仓；买卖双方净额各扣示例成本，单位元。"

    info = dict(
        role=role,
        focus=ROLES[role],
        scope=packet["scope"],
        cards=visible,
        allowed_supports=obs,
        required_constraints=packet["required_constraints"],
        policy=policy,
        prior=_prior(role, turns),
    )
    if "equity" in packet["scope"]["modules"]:
        info["verified_cash_coverage"] = cash_facts(packet)
    if "etf" in packet["scope"]["modules"]:
        info["verified_premium"] = premium_fact(packet)
        system += "price_vs_nav 的 above 表示溢价，买方付出额外成本；below 是折价。不要为角色立场颠倒价差。"
    if joint or gold or silver or aluminum:
        from .volatility_review import verified

        facts = verified(packet)
        if routed(packet):
            compact(info, facts)
            system += "仓单与周库存的业务日期只用各卡period，known_at只是可见时点。不推断发布时间或跳空时段。跨式只比较同一合约同一买卖方。单个月差反转不等于全曲线反转；反证只说局部价差，不推断全曲线。"
            duties = assignment(packet["scope"], visible, role)
            if duties:
                info["key_evidence"] = duties
                system = system.replace("只引用1至3条直接用到的证据", "引用1至6条直接用到的证据")
                system += (
                    "务必在reason中照录key_evidence的observation并简述其影响，supports包含其全部refs。"
                    + "".join(HINTS[k] for k in duties)
                )
            if "curve" in fields:
                system += "近高远低称Backwardation，近低远高称Contango。反证只写价格关系。只分析有直接引用的月份，避免跨月泛化。"
            if "supply_demand" in fields and packet["scope"]["symbols"][0].startswith("CU"):
                system += "ICSG两项余额均为全球精炼铜，sa表示季调。月报与当日仓单不同时。"
            if "sign_settle_minus_close" in info:
                system += "换手和费用比较取sign_settle_minus_close的符号：负表示结算更低；别由损益倒推。"
            if "net_sign_close_then_settle" in info:
                system += (
                    "净损益符号见 net_sign_close_then_settle，按收盘、结算排序，正盈利负亏损。"
                    "按合约同侧比较，首尾同号表示盈亏方向不变。切勿与IV减RV的符号混淆。"
                )
            if role == "Conservative Analyst" and "hf_rv" in fields:
                system += "核实高频总波动和连续部分，引用hf_rv；分钟频率只认minutes，frequency_days=1是日频。"
            system += (
                "每卡按 card_defaults、同名 field_defaults、单卡依次覆盖。只引用 allowed_supports。"
                "你仅见职责内的卡，缺项不代表全市场缺失。上游发言仅供质疑，不作事实依据。"
            )
            for row in info["prior"]:
                for key in ("reason", "falsifier"):
                    if key in row:
                        row[key] = re.sub(
                            r"E[0-9a-f]{10}", lambda m: m[0] if m[0] in visible else "〔上游引用〕", row[key]
                        )
            if role in ("News Analyst", "Social Analyst"):
                system += (
                    "仓单、席位和价格只是背景，不能代替新闻或社交数据。无直接证据时引用背景说明缺口并弃权。"
                )
            if joint and role in ("Trader", "Conservative Analyst"):
                system += "对照收盘、结算两套跨式的成本及对冲结果并分别引用，标记日数不等于交易次数。"
        else:
            info["verified_volatility"] = facts
        if any(c["field"] == "month_iv" for c in packet["cards"].values()):
            specialties = {
                "Market Analyst": ("seat_positioning", "curve"),
                "Fundamentals Analyst": ("warrants", "supply_demand"),
                "Bull Researcher": ("month_iv", "hf_rv"),
                "Bear Researcher": ("month_iv", "straddle_settle"),
                "Trader": ("straddle_close", "straddle_settle"),
                "Conservative Analyst": ("straddle_close", "straddle_settle", "hf_rv"),
                "Portfolio Manager": ("month_iv", "straddle_close", "straddle_settle"),
            }
            focus = specialties.get(role, ())
            if focus:
                required = [ref for duty in info.get("key_evidence", {}).values() for ref in duty["refs"]]
                anchor = packet["scope"]["symbols"][0]
                candidates = sorted(
                    (k for k, c in visible.items() if c["field"] in focus and k in obs),
                    key=lambda k: (visible[k]["scope"] != anchor, focus.index(visible[k]["field"]), k),
                )
                if role == "Conservative Analyst" and required:
                    candidates = [
                        k
                        for k in candidates
                        if visible[k]["scope"] == anchor
                        and visible[k]["field"] in ("straddle_close", "straddle_settle")
                    ]
                info["priority_refs"] = list(dict.fromkeys(required + candidates))[:6]
                system += "优先核实并引用 priority_refs 中与判断直接相关的记录。"

    if aluminum:
        if not joint:
            info.pop("verified_volatility", None)
        if duties:
            info["priority_refs"] = list(dict.fromkeys(k for d in duties.values() for k in d["refs"]))
        system = system.replace("理由约80字，反证约35字", "理由为指定观察加一句研究判断，反证只写一句")
        system += (
            "严格要求：先复制各条observation至reason各一次，句号隔开，supports包含指定全部refs。仅在末尾补一句定性判断，反证写若取得何种证据则重估。"
            "除指定句外只用简短中文，不写任何数字、英文代码、日期、单位、方向高低、主力或其他行情事实。无新闻及社交样本的相应角色弃权。"
            "不复述上游，不引入库存变化或终端消费判断。强调本角色最需要的新增证据。"
            "每个指定句完整抄录一次，其他文字限一句不超过二十个汉字的推断，勿写字段名、合约代号、时段长度、数值、价格关系或指令文字。"
            "不能以单期数据判断量能、升贴水变化或隐波涨跌。反证中也只写新增证据种类，不写数字。"
        )
        if role == "Market Analyst":
            system += "只讨论报价时点差异对基差代表性的影响。除指定句，只说两项数据，不出现升贴水、主力、代码等词或波动判断。"
        if joint:
            system += "仅保守风控本角色解释日内对冲难以覆盖隔夜跳空。其余角色不提跳空。两套标记不是成交。历史波动对照不是错价证据。"
    if silver:
        # The general prompt encourages copying too many upstream numbers. Keep the
        # packet unchanged and ask for a judgment on this role's evidence only.
        system = system.replace(
            "理由约80字，反证约35字", "理由在指定观察后只加一句不超过二十五字的解释，反证一句不超过三十字"
        )
        info["focus"] = {
            "Market Analyst": "只评价递延合约能否代表即期市场，不描述量能或升贴水。",
            "Bull Researcher": "解释贵金属证据对多方的价值和局限。",
            "Bear Researcher": "指出把铜价当终端需求证据的不足。",
            "Trader": "讨论复核条件，不输出任何订单或标的代码。",
            "Aggressive Analyst": "关注放弃跟踪的代价，不推断后续涨跌。",
            "Neutral Analyst": "仅评价证据是否充分，切勿复述具体的波动率比较。",
            "Conservative Analyst": "说明风险限制，不定位跳空时段。",
        }.get(role, ROLES[role])
        if not joint:
            info.pop("verified_volatility", None)
        if duties:
            info["priority_refs"] = list(dict.fromkeys(ref for d in duties.values() for ref in d["refs"]))
        system += (
            "完整逐字复制各条observation至reason并用句号隔开，supports包含全部指定refs；编号只写数组。"
            "不要转述上游观点。不要写高于、低于、升贴水、相对强弱、量能、资金流，不评价别的分析师能看到什么。"
            "只给本职判断与反证；严禁添加数值、代码和行情事实。定性说明单句且不超过二十五字，反证从若开始。"
            "禁止提及席位、开盘、夏普、递延变动与仓库库存。收盘只有单个时点的递延差，不说明同向或反向。"
            "每条指定观察原样只写一次。禁止另加半数、几成等中文数量。不要将跨式买方称作买权，禁止声称单腿盈亏。"
            "除此之外仅写一条简短定性推论和可观察的反证；两处均勿写数字、代码、方向比较、主力或价差高低。无一手新闻或社交证据则相应角色弃权。"
            "勿从仓单推导总库存，不凭单日断言资金流、成交变化或下游需求。反证写若取得独立实物数据等条件。"
            "严格要求：先照录每条指定观察，其他正文和反证只写短中文句子。不要写日期、编号、合约代码、窗口长度、英文字段名、数字或百分号。"
            "仅解释证据对本角色判断的影响，禁止补充任何数值，不得将回归方向说反，因变量是白银。"
        )
        if role in ("News Analyst", "Social Analyst"):
            system += "仅在指定观察后补缺少直接证据故弃权，用公开新闻或社交样本作反证。不要重复行情或合约名。"
        if joint:
            system += "标记不是成交；交易员只引该合约两本账，保守风控请明确说明日内对冲难以覆盖隔夜跳空。"
    if gold:
        if not joint:
            info.pop("verified_volatility", None)
        else:
            system += "结算对照另用结算价计算Delta和手数，不能视作收盘交易。示例费用非实盘。高频总RV含跳空，差额不是跳空贡献。"
        system += (
            "指定交割月仅称‘该合约’，不可称‘主力’。仓单不等于库存；持仓与成交只有单期，禁止说平稳、放大、收缩、处高低位。"
            "基差采用现货减同月期货收盘，负数仅称‘现货贴水’，正数称‘现货升水’。不要比较现货与期货结算。"
            "仓单变化仅对比前一日，不能外推整周或整月。单个合约的不同回看长度不是不同交割月。"
            "不要比较窗口涨幅。仅调整后R²可以为负，未调整R²不可为负。"
            "无须复述其他角色事实。除指定观察外，理由限一条简短定性判断，反证限一条可观察条件，尽量不重复上游。"
            "严格执行：reason和falsifier除原样照录的observation外，禁止一切数字（不写金额、百分比、日期、R²数值和编号）。"
            "每个观察句独立成句，以句号分隔。无需抄卡片表格。只写一条本角色的定性推论和一个短反证条件。"
            "单期GLD和COT没有历史分位，不得说偏高、低位或拥挤。不能直接比较美元金价与沪金高低。"
            "仓单不变不代表周库存不变。无同步盘口，统一写‘仅为历史标记’。单对月差仅推翻该月差，不能反驳全曲线。"
        )
        if joint:
            system += "IV与RV比较必须分清日频收盘和分钟总波动两种口径；除指定观察句外勿断言隐波偏高或偏低。"
        if role == "Trader" and joint:
            system += "照抄指定买方观察句后，仅解释对冲限制，不写卖方、不写盈亏金额或其他月份；反证只写若取得同步盘口则复核。"
        if duties:
            info["priority_refs"] = list(dict.fromkeys(ref for d in duties.values() for ref in d["refs"]))
            system += "先在reason中完整复制每个observation，supports必须包含priority_refs的所有编号，再解释含义；不要在正文写编号。"
    if packet.get("sensitivity"):
        info["sensitivity"] = packet["sensitivity"]
        info["ttm_vs_annual_yi"] = [
            [r["pe"], r["ttm_position"], round(r["gap_cny"] / 1e8, 3) if r["gap_cny"] is not None else None]
            for r in thresholds(packet)
        ]
        system += (
            "ttm_vs_annual_yi=[PE,滚动归母相对年度门槛的位置,绝对差额(亿元)]。below已低于，above已高于。"
        )
    if any("reason_ref" in row or "falsifier_ref" in row for row in info["prior"]):
        system += "prior 中重复原文用 _ref 引回首处，格式为从0起的行号.字段。"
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
