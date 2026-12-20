"""Typed volatility comparisons. Public review uses only verified observations."""

import math
import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal


def _valid(x):
    return type(x) in (float, int) and math.isfinite(x)


def _check(ok, reason="volatility mismatch"):
    if not ok:
        raise ValueError("numeric " + reason)


def comparison(iv, rv):
    _check(_valid(iv) and _valid(rv) and iv > 0 and rv >= 0)
    delta = 100 * (iv - rv)
    return delta, ("equal" if abs(delta) < 1e-9 else "above" if delta > 0 else "below")


def verified(packet):
    scope = packet["scope"]
    if "options" not in scope["modules"] or "commodity" not in scope["modules"]:
        return []
    rows = []
    cards = packet["cards"]
    day = scope["day"]
    for key, c in cards.items():
        if c["field"] not in ("volatility", "month_iv"):
            continue
        v = c["values"]
        name = c["scope"]
        if scope["symbols"][0].startswith("AL") and not scope.get("relation"):
            _check(
                bool(re.fullmatch(r"AL\d{2}(?:0[1-9]|1[0-2])\.SHF", name)) and c.get("use") == "observation",
                "aluminum contract mismatch",
            )
        if scope["symbols"][0].startswith("AG") and not scope.get("relation"):
            _check(
                bool(re.fullmatch(r"AG\d{2}(?:0[1-9]|1[0-2])\.SHF", name)) and c.get("use") == "observation",
                "silver contract mismatch",
            )
        if scope["symbols"][0].startswith("AU") and not scope.get("relation"):
            _check(bool(re.fullmatch(r"AU\d{4}\.SHF", name)), "gold contract mismatch")
            _check(c.get("use") == "observation", "gold observation required")
        n = v.get("term_trading_days")
        if "rv_term" not in v:
            continue
        _check(c["period"] == day and type(n) is int and n >= 2 and c["known_at"] <= scope["as_of"])
        matches = [
            (k, y)
            for k, y in cards.items()
            if y["field"] == "contract_rv" and y["scope"] == name and y["values"].get("observations") == n
        ]
        _check(len(matches) == 1)
        rid, rv = matches[0]
        q = rv["values"]
        _check(
            rv["period"] == day
            and q["end"] == int(day)
            and q["start"] < q["end"]
            and q["annualization"] == 252
            and rv["known_at"] <= scope["as_of"]
        )
        _check(math.isclose(v["rv_term"], q["value"], abs_tol=1e-9))
        for field, basis, spread in [
            ("atm_iv", "close", "spread_term_vp"),
            ("settle_iv", "settle", "settle_spread_vp"),
        ]:
            if field not in v:
                continue
            diff, sign = comparison(v[field], q["value"])
            _check(math.isclose(diff, v[spread], abs_tol=1e-6))
            rows.append(
                dict(
                    symbol=name,
                    iv_basis=basis,
                    iv_pct=round(100 * v[field], 6),
                    rv_close_pct=round(100 * q["value"], 6),
                    start=q["start"],
                    end=q["end"],
                    observations=n,
                    iv_minus_rv_points=round(diff, 6),
                    iv_vs_past_rv=sign,
                    refs=[key, rid],
                )
            )
    merged = {}
    for fact in rows:
        key = (fact["symbol"], fact["iv_basis"])
        if key not in merged:
            merged[key] = fact
            continue
        obs = merged[key]
        _check(all(obs[k] == fact[k] for k in ("start", "end", "observations", "iv_vs_past_rv")))
        _check(
            all(
                math.isclose(obs[k], fact[k], abs_tol=1.1e-5)
                for k in ("iv_pct", "rv_close_pct", "iv_minus_rv_points")
            )
        )
        obs["refs"] = list(dict.fromkeys(obs["refs"] + fact["refs"]))
    return list(merged.values())


def _match(text, value):
    x = Decimal(text)
    step = Decimal(1).scaleb(-len(text.partition(".")[2]))
    return Decimal(str(value)).quantize(step, rounding=ROUND_HALF_UP) == x


RV = r"(?:RV|实现波动率|已实现波动率|历史波动率)"
HORIZON = re.compile(
    rf"(?:(\d{{1,3}})(?:个)?(?:交易)?[日天](?:收盘|日频|历史|的)?{RV}|{RV}(\d{{1,3}})(?:D|日|天|(?=约|为|是|等于|:|=)))"
    + r"(?:约为|约|为|等于|是|:|=)?([0-9]+(?:\.[0-9]+)?)(%?)"
)
PAIR = re.compile(r"(?:ATM)?IV(?:减去?|[-])RV(?:TERM)?|RV(?:TERM)?(?:减去?|[-])(?:ATM)?IV")
BAD_TRADE = (
    r"低估|偏低估|便宜|偏贵|高估|低定价|值得[买卖]|[应可](?:当|以)?[买卖]|做多波动|做空波动|买入信号|卖出信号"
)


def _interpret(text):
    # A gap against historical volatility is not evidence of a tradable mispricing by itself.
    for part in re.split(r"[。;!？?]", text):
        pair = PAIR.search(part)
        relative = re.search(r"(?:IV|RV)(?:显著|略)?(?:高于|低于|大于|小于|[<>])(?:\d+日)?(?:RV|IV)", part)
        if not pair and not relative:
            continue
        for hit in re.finditer(BAD_TRADE, part):
            prefix = part[max(0, hit.start() - 16) : hit.start()]
            if not re.search(r"不|未|无|难|不能|尚缺|并非|否定|排除|避免|缺乏", prefix):
                raise ValueError("numeric spread inference")


def validate_volatility(op, packet):
    scope = packet["scope"]
    if "options" not in scope["modules"] or "commodity" not in scope["modules"]:
        return
    facts = verified(packet)
    for raw in (op.reason, op.falsifier):
        text = re.sub(r"[\s_]", "", unicodedata.normalize("NFKC", raw).upper()).translate(
            str.maketrans("−–—", "---")
        )
        for cn, n in [("六十", "60"), ("二十", "20"), ("十", "10"), ("五", "5")]:
            text = text.replace(cn + "日", n + "日")
        text = re.sub(
            r"(?<![0-9.])(\d+(?:\.\d+)?%?)(?:是|为|对应)(\d+)(?:个交易)?日(RV|实现波动率)",
            r"\2日RV为\1",
            text,
        )
        text = re.sub(r"RV[(](\d+)(?:日|天|D|个交易日)[)]", r"\1日RV", text)
        _interpret(text)
        validate_balance(text, packet)
        # Do not infer a time trend from two different lookback lengths at one cutoff.
        if re.search(r"仓单[^。;]{0,22}\d(?:,?\d)*张", text):
            raise ValueError("numeric warrant unit")
        if re.search(
            r"(?:短窗|短期|短周期)(?:波动率?|RV)(?:仍在|正在|持续|在|继续|已经)?(?:抬升|上升|走高|回落|下降)",
            text,
        ) and not re.search("若|如果|一旦|不能|无法", text):
            raise ValueError("numeric missing trend")
        for clause in re.split("[。;,]", text):
            symbols = re.findall(r"(?:CU|AG|AU|NI|SN|AL|ZN|PB|AO|AD|HC|SS|RB)\d{4}(?:\.SHF)?", clause)
            symbol = (symbols[-1].split(".")[0] + ".SHF") if symbols else scope["symbols"][0]
            basis = "settle" if "结算" in clause else "close"
            for match in HORIZON.finditer(clause):
                n = int(match[1] or match[2])
                value = match[3]
                freq = re.search(r"(?<!\d)(15|5)分钟", clause)
                field = "hf_rv" if freq else "contract_rv"
                candidates = [
                    (ref, c["values"])
                    for ref, c in packet["cards"].items()
                    if c["scope"] == symbol
                    and c["period"] == scope["day"]
                    and c["field"] == field
                    and c["values"].get("observations") == n
                    and (not freq or c["values"].get("minutes") == int(freq[1]))
                ]
                _check(len(candidates) == 1, "window unavailable")
                rid, v = candidates[0]
                vkey = "continuous" if freq and "连续" in clause else "value"
                _check(_match(value, v[vkey] * (100 if match[4] else 1)), "rv window value")
                _check(
                    rid in op.supports
                    or any(
                        f["symbol"] == symbol
                        and f["observations"] == n
                        and any(ref in op.supports for ref in f["refs"])
                        and not freq
                        for f in facts
                    ),
                    "rv reference",
                )
            direct = re.search(
                r"(?:ATM)?IV(?:显著|略|明显)?(高于|低于|大于|小于|等于|>|<|=)(?:(\d+)日)?RV", clause
            )
            reverse = re.search(
                r"(?:(\d+)日)?RV(?:显著|略|明显)?(高于|低于|大于|小于|等于|>|<|=)(?:ATM)?IV", clause
            )
            if (direct or reverse) and not re.search("若|如果|一旦|未来|假设|并非|不代表|不能", clause):
                group = [f for f in facts if f["symbol"] == symbol and f["iv_basis"] == basis]
                _check(len(group) == 1)
                observed = group[0]
                phrase, n = (direct[1], direct[2]) if direct else (reverse[2], reverse[1])
                window = int(n) if n else observed["observations"]
                candidates = [
                    c["values"]["value"]
                    for c in packet["cards"].values()
                    if c["field"] == "contract_rv"
                    and c["scope"] == symbol
                    and c["period"] == scope["day"]
                    and c["values"]["observations"] == window
                ]
                _check(len(candidates) == 1)
                difference = observed["iv_pct"] - 100 * candidates[0]
                if not direct:
                    difference = -difference
                _check(
                    difference > 1e-6
                    if phrase in ("高于", "大于", ">")
                    else difference < -1e-6
                    if phrase in ("低于", "小于", "<")
                    else abs(difference) <= 1e-6
                )
            for match in PAIR.finditer(clause):
                tail = clause[match.end() :]
                inverse = match[0].startswith("RV")
                direction = re.match(r"(?:当前|现|为|是)?(正|负|大于0|小于0|等于0|>0|<0|=0(?!\.))", tail)
                number = re.match(
                    r"(?:当前|现|约为|约|为|是|=|:)?([+-]?\d+(?:\.\d+)?)(个波动率点|个百分点|点|VP|%)", tail
                )
                if not direction and not number:
                    continue
                if re.search("若|如果|一旦|将来|未来", clause[: match.start()]):
                    continue
                rows = [v for v in facts if v["symbol"] == symbol and v["iv_basis"] == basis]
                _check(len(rows) == 1, "spread basis unavailable")
                row = rows[0]
                delta = row["iv_minus_rv_points"] * (-1 if inverse else 1)
                _check(
                    any(
                        ref in op.supports and packet["cards"][ref]["field"] in ("month_iv", "volatility")
                        for ref in row["refs"]
                    )
                )
                if number:
                    _check(number[2] != "%" and _match(number[1], delta), "spread value")
                elif direction:
                    sign = direction[1]
                    _check(
                        delta > 0
                        if sign in ("正", "大于0", ">0")
                        else delta < 0
                        if sign in ("负", "小于0", "<0")
                        else delta == 0
                    )


def validate_balance(text, packet):
    """Check numerical ICSG balance claims only against the matching balance definition."""
    balances = [
        c["values"]
        for c in packet["cards"].values()
        if c["field"] == "supply_demand"
        and c["scope"] == packet["scope"]["symbols"][0]
        and c["scope"].startswith("CU")
    ]
    if len(balances) != 1 or "ICSG" not in text:
        return
    for part in re.split(r"[。;,]", text):
        if re.search(r"若|假设|未来|下期|预测", part):
            continue
        for hit in re.finditer(
            r"(缺口|短缺|过剩|盈余|平衡)(?:约|为|达|:|约为)?([+\-]?\d+(?:\.\d+)?)(千吨|万吨|吨|KT)", part
        ):
            label, amount, unit = hit.groups()
            key = (
                "sa_refined_balance"
                if re.search(r"(?<!未)季调|季节调整后|SAREFINED", part)
                else "refined_balance"
            )
            raw = balances[0].get(key)
            if not _valid(raw):
                raise ValueError("numeric supply unavailable")
            if label != "平衡" and ((raw < 0) != (label in ("缺口", "短缺"))):
                raise ValueError("numeric supply direction")
            scale = {"千吨": 1, "KT": 1, "万吨": 0.1, "吨": 1000}[unit]
            if not _match(amount, (raw if label == "平衡" else abs(raw)) * scale):
                raise ValueError("numeric supply unit")
