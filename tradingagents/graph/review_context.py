"""Lossless per-role projections of a public commodity/option evidence packet."""

import re
import unicodedata
from collections import Counter

from ..local_research.identity import encoded
from .review_quality_gate import validate_quality

# These roles review the same market but answer different questions. Unknown
# evidence (including any future cross-asset additions) stays visible by default.
MARKET = {"future", "futures_trend", "curve", "seat_positioning"}
PHYSICAL = {"supply_demand", "weekly_stock", "spot", "basis", "warrants"}
VOL = {"month_iv", "volatility", "contract_rv"}
BOOKS = {"straddle_close", "straddle_settle"}
GOLD_RATES = {"gold_DFII10", "gold_DTWEXBGS", "gold_DEXCHUS", "gold_VIXCLS", "gold_fit"}
GOLD_WORLD = {"gold_lbma", "gold_comex", "gold_DEXCHUS"}
GOLD_FLOWS = {"gold_gld", "gold_cot"}
GOLD = GOLD_RATES | GOLD_WORLD | GOLD_FLOWS
GOLD_FOCUS = {
    "Market Analyst": GOLD_RATES | GOLD_WORLD,
    "Fundamentals Analyst": GOLD_WORLD | GOLD_FLOWS,
    "News Analyst": {"gold_VIXCLS", "gold_DFII10"},
    "Social Analyst": GOLD_FLOWS,
    "Trader": GOLD_WORLD,
    "Conservative Analyst": GOLD_RATES,
    "Aggressive Analyst": GOLD_FLOWS | GOLD_WORLD,
    "Neutral Analyst": GOLD_RATES | GOLD_FLOWS,
}
SILVER = {"silver_fit", "silver_lbma", "silver_slv", "silver_pmi"}
ALUMINUM = {"al_inputs", "al_social", "al_export", "al_pmi", "al_premium", "al_output"}
KNOWN = ALUMINUM | SILVER | MARKET | PHYSICAL | VOL | BOOKS | {"hf_rv"} | GOLD
ARGUMENT = MARKET | {"basis", "warrants", "supply_demand", "weekly_stock"} | VOL
FOCUS = {
    "Market Analyst": MARKET | {"basis", "warrants"},
    "Fundamentals Analyst": PHYSICAL | {"future", "curve"},
    "News Analyst": {"supply_demand", "weekly_stock", "warrants", "future"},
    "Social Analyst": {"future", "seat_positioning", "futures_trend"},
    "Bull Researcher": ARGUMENT | {"hf_rv"},
    "Bear Researcher": ARGUMENT | BOOKS,
    "Research Manager": ARGUMENT | BOOKS | {"hf_rv"},
    "Trader": VOL | BOOKS | {"future", "curve", "hf_rv", "basis", "seat_positioning"},
    "Aggressive Analyst": MARKET | VOL | {"basis", "warrants", "hf_rv"},
    "Conservative Analyst": VOL | BOOKS | {"hf_rv", "warrants", "weekly_stock", "seat_positioning", "basis"},
    "Neutral Analyst": VOL | BOOKS | {"hf_rv", "basis", "curve", "warrants", "seat_positioning"},
    "Portfolio Manager": KNOWN,
}


def routed(packet):
    scope = packet["scope"]
    if (
        len(scope["symbols"]) == 1
        and not scope.get("relation")
        and re.fullmatch(r"(?:AU|AG|AL)\d{4}\.SHF", scope["symbols"][0])
        and scope["modules"] in (["commodity"], ["commodity", "options"])
    ):
        return True
    return (
        set(scope["modules"]) == {"commodity", "options"}
        and len(scope["symbols"]) == 1
        and any(c["field"] == "month_iv" for c in packet["cards"].values())
    )


def role_cards(packet, role):
    cards = packet["cards"]
    if not routed(packet) or role == "Portfolio Manager":
        return cards
    focus = FOCUS[role]
    anchor = packet["scope"]["symbols"][0]
    if anchor.startswith("AU"):
        focus = focus | GOLD_FOCUS.get(role, GOLD) | {"future"}
    if anchor.startswith("AG"):
        focus = (
            focus
            | {"future"}
            | {
                "News Analyst": {"silver_pmi"},
                "Social Analyst": {"silver_slv"},
                "Fundamentals Analyst": {"silver_pmi", "silver_slv"},
                "Market Analyst": {"silver_lbma", "silver_fit"},
                "Trader": {"silver_fit"},
                "Conservative Analyst": {"silver_fit"},
                "Neutral Analyst": {"silver_fit", "silver_pmi"},
            }.get(role, SILVER)
        )
    if anchor.startswith("AL"):
        focus = (
            focus
            | {"future"}
            | {
                "Market Analyst": {"al_premium"},
                "Social Analyst": {"al_social"},
                "News Analyst": {"al_pmi"},
                "Trader": {"al_inputs"},
                "Conservative Analyst": {"al_inputs", "al_social"},
                "Neutral Analyst": {"al_inputs", "al_export", "al_pmi"},
                "Aggressive Analyst": {"al_social", "al_export"},
            }.get(role, ALUMINUM)
        )
    # Always retain the matched RV when an IV is shown, and keep the two marks together.
    terms = {
        (c["scope"], c["values"].get("term_trading_days"))
        for c in cards.values()
        if c["field"] in ("month_iv", "volatility")
    }

    def include(ref, c):
        field = c["field"]
        if c["use"] != "observation" or ref in packet["required_constraints"] or field not in KNOWN:
            return True
        if field not in focus:
            return False
        primary = c["scope"] == anchor
        if field in BOOKS and role not in ("Trader", "Conservative Analyst"):
            return primary
        if field == "hf_rv":
            if role == "Conservative Analyst":
                return True
            if role == "Trader":
                return primary or (c["scope"], c["values"].get("observations")) in terms
            return primary and (c["scope"], c["values"].get("observations")) in terms
        if field in VOL:
            if role in ("Aggressive Analyst", "Neutral Analyst") and not primary:
                return False
            if field == "contract_rv" and not primary:
                return (c["scope"], c["values"].get("observations")) in terms
        return True

    selected = {k: c for k, c in cards.items() if include(k, c)}
    if not any(c["use"] == "observation" for c in selected.values()):
        # Sparse panels must still permit a cited abstention. No synthetic references.
        fallback = min((k for k, c in cards.items() if c["use"] == "observation"), default=None)
        if fallback is not None:
            selected[fallback] = cards[fallback]
    return selected


def _sign(value):
    return (value > 0) - (value < 0)


def _paired_marks(cards):
    """Compare one side across price bases, never one side against the other."""
    groups = {}
    for card in cards.values():
        if card["field"] in BOOKS and card["use"] == "observation":
            group = groups.setdefault(card["scope"], {})
            group[card["field"]] = card["values"]
    result = {}
    for symbol, group in groups.items():
        if set(group) != BOOKS:
            continue
        close, settle = group["straddle_close"], group["straddle_settle"]
        if any(close.get(k) != settle.get(k) for k in ("strike", "day_0", "day_5", "lots_per_leg")):
            continue
        result[symbol] = (close, settle)
    return result


def _ledger_signs(cards):
    result = {}
    for symbol, (close, settle) in _paired_marks(cards).items():
        if all(k in close and k in settle for k in ("buyer_net", "seller_net")):
            result[symbol] = {k: [_sign(close[k]), _sign(settle[k])] for k in ("buyer_net", "seller_net")}
    return result


def _mark_costs(cards):
    """Give each role a paired comparison without exposing other months' books."""
    rows = {}
    for symbol, pair in _paired_marks(cards).items():
        close, settle = pair
        if all(k in row for k in ("turnover", "fees") for row in pair):
            rows[symbol] = {k: _sign(settle[k] - close[k]) for k in ("turnover", "fees")}
    return rows


def _mark_claims(text, anchor, cards):
    periods = {
        c["field"]: str(c["period"]).replace("-", "")
        for c in cards.values()
        if c["scope"] == anchor and c["field"] in ("weekly_stock", "warrants")
    }
    if (
        "仓单" in text
        and "周库存" in text
        and len(set(periods.values())) == 2
        and re.search(r"周库存同期[增减]|仓单同期[增减]", text)
    ):
        raise ValueError("numeric inventory dates")
    for sentence in re.split("[。;!?]", text):
        if re.search("假设|若|如果|未来|一旦", sentence):
            continue
        if re.search(r"注销(?:仓单)?(?:量|数)?(?:约|为|达|了|共|计|至|:|=|近|有)*[+-]?\d", sentence):
            raise ValueError("numeric warrant cancellation unavailable")
        match = re.search(
            r"(结算|收盘)(?:端|口径|价|的|标记)?[^。;]{0,18}?(换手|费用|成本|手续费)(?:与|及|和|、)?(费用|成本|手续费|换手)?(?:均|也|都|明显)?(?:更|较|偏)(高|低|大|小|多|少)",
            sentence,
        )
        if not match or re.search(r"并非|不比|未见|不一定|未必", sentence[: match.start()]):
            continue
        symbols = re.findall(r"(?:CU|AU|AG|AL)\d{4}", sentence[: match.start()])
        symbol = symbols[-1] + ".SHF" if symbols else anchor
        costs = _mark_costs(cards).get(symbol)
        if not costs:
            continue
        sign = (1 if match[4] in "高大多" else -1) * (1 if match[1] == "结算" else -1)
        for key in (match[2], match[3]):
            if key and costs["turnover" if key == "换手" else "fees"] != sign:
                raise ValueError("numeric paired hedge costs")


def _spot_basis(cards, anchor):
    for c in cards.values():
        if c["field"] == "basis" and c["scope"] == anchor and c["use"] == "observation":
            return c["values"].get("legs.anchor.spot_minus_futures")
    return None


def _check_physical_and_marks(text, anchor, cards):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).upper())
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    if re.search(r"(?:仓单|周库存)[^。,;、手吨]{0,14}\d(?:万)?(?:手|张)", text):
        raise ValueError("numeric warehouse unit")
    if re.search(r"(?:仓单[与和、及]周库存|周库存[与和、及]仓单)[^。;]{0,20}单位(?:不同|不一|有别)", text):
        raise ValueError("numeric inventory unit")
    _mark_claims(text, anchor, cards)
    basis = _spot_basis(cards, anchor)
    pairs = _ledger_signs(cards)
    for sentence in re.split("[。;!?]", text):
        if not sentence:
            continue
        for clause in sentence.split(","):
            if re.search("若|如果|未来|一旦|假设|并非|尚未|未必|不代表", clause):
                continue
            spot = re.search(
                r"现货(?:较|对|相对)?(?:沪铜|沪金|沪铝|(?:CU|AU|AG|AL)\d{4}(?:\.SHF)?|近月|期货)?(?:为|呈|处于)?(升水|贴水)",
                clause,
            )
            if spot and basis is not None and _sign(basis) != (1 if spot[1] == "升水" else -1):
                raise ValueError("numeric spot basis direction")
        # 'IV changed sign; straddle did not' must not trigger the reverse rule.
        claim = re.search(
            r"跨式[^。;]{0,28}?(?:净额|损益|盈亏|净收益|账面符号|盈亏符号|正负号)[^。;,]{0,18}?(?:翻转|反向|反转|反号|变号|逆转|符号改变|正负改变|符号变化|而变)",
            sentence,
        )
        if not claim or re.search("若|如果|未来|一旦|假设", sentence[: claim.start()]):
            continue
        if re.search("不|未|无|不能|并非|尚难|是否|IV|RV", claim[0]):
            continue
        if claim[0].endswith("而变") and not re.search("符号|正负", claim[0]):
            continue
        symbols = re.findall(r"(?:CU|AU|AG|AL)\d{4}", sentence)
        symbol = symbols[-1] + ".SHF" if symbols else anchor
        signs = pairs.get(symbol)
        sides = (
            ("buyer_net",)
            if "买方" in claim[0]
            else ("seller_net",)
            if "卖方" in claim[0]
            else ("buyer_net", "seller_net")
        )
        if not signs or not all(signs[k][0] * signs[k][1] < 0 for k in sides):
            raise ValueError("numeric ledger sign")


def require_visible(opinion, packet, role):
    if not routed(packet):
        return
    cards = role_cards(packet, role)
    if not set(opinion["supports"]) <= set(cards):
        raise ValueError("citation outside role view")
    anchor = packet["scope"]["symbols"][0]
    if anchor.startswith(("CU", "AU", "AG", "AL")):
        validate_quality(opinion, packet["scope"], cards, role)
        for key in ("reason", "falsifier"):
            _check_physical_and_marks(opinion[key], anchor, cards)
            text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", opinion[key]).upper())
            if re.search(r"结算(?:价)?(?:口径)?(?:的)?(?:\d+日)?(?:RV|已实现波动率)", text):
                raise ValueError("numeric close rv required")
            for match in re.finditer(r"(\d+)分钟(?:频率|口径|的)?(?:RV|已实现波动率)", text):
                if not any(
                    cards[k]["field"] == "hf_rv" and cards[k]["values"].get("minutes") == int(match[1])
                    for k in opinion["supports"]
                ):
                    raise ValueError("numeric intraday frequency")


def compact(info, facts):
    """Share only exact repeats. Dates, scope and sources can differ within a field."""
    cards = info["cards"]
    defaults = {}
    anchor = info["scope"]["symbols"][0]
    basis = _spot_basis(cards, anchor)
    if basis is not None:
        info["spot_vs_future"] = {1: "现货升水", 0: "平水", -1: "现货贴水"}[_sign(basis)]
    costs = _mark_costs(cards)
    if costs:
        info["sign_settle_minus_close"] = costs
    signs = _ledger_signs(cards)
    if signs:
        info["net_sign_close_then_settle"] = signs
    for name in ("scope", "period", "known_at", "use"):
        counts = Counter(c[name] for c in cards.values())
        if counts:
            value, count = min(counts.items(), key=lambda pair: (-pair[1], str(pair[0])))
            if count > 1:
                defaults[name] = value
    # A source's timestamp is never substituted for the observation period.
    shared = {}
    for field in sorted({c["field"] for c in cards.values()}):
        group = [c for c in cards.values() if c["field"] == field]
        if len(group) < 2:
            continue
        first = group[0]
        item = {}
        for k in ("source", "known_at"):
            if first[k] != defaults.get(k) and all(c[k] == first[k] for c in group):
                item[k] = first[k]
        if item:
            shared[field] = item
    info["card_defaults"] = defaults
    info["field_defaults"] = shared
    info["cards"] = {
        ref: {k: v for k, v in c.items() if k not in defaults or defaults[k] != v} for ref, c in cards.items()
    }
    for c in info["cards"].values():
        for key in shared.get(c["field"], {}):
            c.pop(key, None)
    # Keep both price bases and direction. The linked cards carry the complete
    # unrounded inputs, period, annualization, frequency and valuation time.
    info["verified_volatility"] = [
        {
            key: f[key]
            for key in ("symbol", "observations", "iv_basis", "iv_minus_rv_points", "iv_vs_past_rv", "refs")
        }
        for f in facts
        if set(f["refs"]) <= set(cards)
    ]
    if encoded(restore_cards(info)) != encoded(cards):
        raise ValueError("role view did not round-trip")


def restore_cards(info):
    return {
        r: {**info.get("card_defaults", {}), **info.get("field_defaults", {}).get(c["field"], {}), **c}
        for r, c in info["cards"].items()
    }
