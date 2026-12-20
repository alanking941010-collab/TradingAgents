"""Prospective SHFE research only. Each batch has one immutable, externally pinned seal."""

import datetime as dt
import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from statistics import mean

from . import feedback
from . import probability_review as pr
from .execution_replay import replay, require, risk
from .identity import digest, encoded
from .iv_verification import calendar, positive, term
from .metal_specs import profile
from .request import clock
from .store import _connect

UNIVERSE = ("CU", "AU", "AG", "AL")
RESERVED = "20261222"
RULE = dict(
    version="shfe.forward.1",
    steps=3,
    anchor="last completed close; paired nearest ATM; tie lower",
    primary="multiclass Brier sum; lower better; matched only",
    bins="max probability: [0,.5),[.5,.7),[.7,1]",
    prior="18 rolling 3-return observations from 21 closes, +1 per class, frozen cut points",
    rv="annualized log RMS, subtract frozen ATM IV",
    iv="same month moving ATM: last minus entry",
    marks="close independently checked by settle; fixed strike selected before entry",
    diagnostic="sign(P[RV high]-P[RV low]) if absolute difference > 10pp else flat; no forecast, no attribution",
    lots=10,
    option_fee=15,
    future_fee=75,
    annualization=252,
    rate=0.015,
    execution_allowed=False,
)


def stamp(day, hour="15:00:00"):
    return dt.date.fromisoformat(day).isoformat() + "T" + hour + "+08:00"


def pins():
    base = Path(__file__).parent
    return {
        p.name: digest(p.read_bytes())
        for p in [
            base / (s + ".py")
            for s in (
                "forward_evaluation",
                "probability_review",
                "execution_replay",
                "iv_verification",
                "metal_specs",
                "request",
                "feedback",
                "store",
                "identity",
                "locked_review",
                "structured_reading",
            )
        ]
    }


def write_once(path, x):
    with path.open("xb") as f:
        f.write(encoded(x))
    return digest(encoded(x))


def read_pin(path, pin):
    raw = path.read_bytes()
    require(not path.is_symlink() and digest(raw) == pin, "pin mismatch")
    return json.loads(raw)


def plan_days(cal, at, metal):
    # Conservative full-day gate: prior open day's evening auction may have begun already.
    dates = sorted(d for d, (flag, t) in cal.items() if flag and t and t <= at)
    past = [d for d in dates if stamp(d) <= at]
    require(len(past) >= 21 and metal in UNIVERSE, "insufficient history")
    i = dates.index(past[-1]) + 1
    while i < len(dates) and (
        stamp(dates[i - 1], "20:55:00") <= at or (metal == "AU" and RESERVED in dates[i : i + 4])
    ):
        i += 1
    window = dates[i : i + 4]
    require(len(window) == 4, "short calendar")
    n, seen = term(cal, past[-21], window[-1])
    require(n == dates.index(window[-1]) - dates.index(past[-21]) and seen and seen <= at, "calendar gap")
    return past[-21:], window, stamp(dates[i - 1], "20:55:00")


def choose(db, metal, anchor, end, at):
    rows = db.execute(
        """select c.underlying_symbol,c.maturity_date,sum(o.vol) from v_cst_option_daily o join v_cst_option_contracts c using(ts_code)
    where o.trade_date=? and c.exchange='SHFE' and c.metal=? and c.maturity_date>? and o.vol>0 and o.updated_at_cst<=? and c.updated_at_cst<=? and coalesce(c.maturity_repaired_at_cst,'')<=?
    group by 1,2 having count(distinct c.call_put)=2 order by 3 desc,1""",
        (anchor, metal, end, at, at, at),
    ).fetchall()
    require(rows, "no liquid expiry after exit")
    code, expiry, _ = rows[0]
    profile(code)
    require(code[:2] == metal and expiry > end, "wrong month")
    return code, expiry


def chain(db, code, expiry, day, cut):
    rows = db.execute(
        """select o.ts_code,c.call_put,c.exercise_price,c.per_unit,c.maturity_date,o.close,o.settle,o.vol,o.updated_at_cst,c.updated_at_cst,c.maturity_repaired_at_cst
    from v_cst_option_daily o join v_cst_option_contracts c using(ts_code) where c.exchange='SHFE' and c.metal=? and c.underlying_symbol=? and o.trade_date=? and o.vol>0 and o.updated_at_cst<=? and c.updated_at_cst<=? and coalesce(c.maturity_repaired_at_cst,'')<=?""",
        (code[:2], code, day, cut, cut, cut),
    )
    book = {}
    for ident, cp, k, m, mat, c, s, v, t, u, r in rows:
        require(
            cp in ("C", "P")
            and positive(k)
            and ident == f"{code}{cp}{k:g}.SHF"
            and m == profile(code).multiplier
            and mat == expiry,
            "wrong leg or multiplier",
        )
        require((cp, k) not in book and stamp(day) <= t <= cut, "duplicate or premature leg")
        book[cp, k] = dict(code=ident, close=c, settle=s, vol=v, known=max(t, u, r or ""))
    return book


def snapshot(db, code, expiry, day, n, cut, fixed=None):
    require(n > 0 and expiry > day and stamp(day) <= cut, "expired or premature")
    rows = db.execute(
        "select close,settle,updated_at_cst from v_cst_futures_daily where ts_code=? and trade_date=? and vol>0 and updated_at_cst<=?",
        (code + ".SHF", day, cut),
    ).fetchall()
    require(len(rows) == 1, "missing or duplicate future " + day)
    f, s, t = rows[0]
    require(positive(f) and stamp(day) <= t <= cut, "future timestamp or price")
    out: dict = dict(
        code=code, day=day, expiry=expiry, n=n, close=f, settle=s, known=t, iv=None, legs={}, issues=[]
    )
    book = chain(db, code, expiry, day, cut)
    paired = [k for cp, k in book if cp == "C" and ("P", k) in book]
    if paired:
        k = min(paired, key=lambda x: (abs(f - x), x))
        out.update(strike=k, atm={cp: book[cp, k] for cp in "CP"})
        try:
            require(abs(k / f - 1) <= 0.03, "ATM beyond 3%")
            out["iv"] = mean(risk(f, k, n, cp, book[cp, k]["close"])["iv"] for cp in "CP")
        except (ValueError, TypeError, ArithmeticError):
            out["issues"].append("unusable ATM " + day)
    else:
        out["issues"].append("no ATM pair " + day)
    if fixed is not None:
        for cp in "CP":
            if (cp, fixed) in book:
                out["legs"][cp] = book[cp, fixed]
            else:
                out["issues"].append(f"missing traded leg {day} {code}{cp}{fixed:g}")
    return out


def measure(rows, iv):
    require(len(rows) == 4, "three intervals required")
    r = [math.log(y["close"] / x["close"]) for x, y in zip(rows, rows[1:])]
    return dict(
        price=100 * sum(r),
        rv=100 * (math.sqrt(252 * mean(v * v for v in r)) - iv),
        iv=100 * (rows[-1]["iv"] - rows[0]["iv"])
        if positive(rows[-1]["iv"]) and positive(rows[0]["iv"])
        else None,
    )


def bucket(x, w):
    require(math.isfinite(x) and positive(w), "label")
    return 0 if x < -w else 2 if x > w else 1


def design(history, window, cut):
    require(len(history) == 21 and len(window) == 4, "window")
    a = history[-1]
    code = a["code"]
    iv = a["iv"]
    b = pr.bands(iv)
    dates = [x["day"] for x in history] + window
    require(dates == sorted(set(dates)) and window[-1] < a["expiry"] and a["n"] > 3, "chronology")
    for i, x in enumerate(history):
        require(
            x["code"] == code
            and x["expiry"] == a["expiry"]
            and x["n"] == a["n"] + 20 - i
            and positive(x["iv"])
            and positive(x["close"]),
            "history drift",
        )
        require(
            stamp(x["day"]) <= x["known"] <= cut
            and all(
                stamp(x["day"]) <= x["atm"][cp]["known"] <= cut
                and x["atm"][cp]["code"] == f"{code}{cp}{x['strike']:g}.SHF"
                for cp in "CP"
            ),
            "future or wrong leg",
        )
    previous = [measure(history[i : i + 4], iv) for i in range(18)]
    prior = {
        k: [(1 + sum(bucket(y[k], w) == j for y in previous)) / 21 for j in range(3)] for k, w in b.items()
    }
    facts = {}

    def add(k, n, value, desc):
        facts[k] = dict(
            value=round(value, 6),
            label=desc,
            status="OK",
            refs=[f"{code}:{k}:{history[-n - 1]['day']}:{a['day']}"],
        )

    add("atm", 0, iv * 100, "同月最近平值双腿收盘隐波均值，百分数")
    add(
        "wing",
        0,
        100
        * (
            risk(a["close"], a["strike"], a["n"], "P", a["atm"]["P"]["close"])["iv"]
            - risk(a["close"], a["strike"], a["n"], "C", a["atm"]["C"]["close"])["iv"]
        ),
        "同一平值执行价认沽减认购隐波点差，非偏斜，或受不同步影响",
    )
    for n in (3, 5, 20):
        h = history[-n - 1 :]
        r = [math.log(y["close"] / x["close"]) for x, y in zip(h, h[1:])]
        add(f"return{n}", n, 100 * sum(r), f"{n}日同月对数收益百分数")
        add(f"rv{n}", n, 100 * math.sqrt(252 * mean(v * v for v in r)), f"{n}日收盘均方根年化实现波动百分数")
        add(f"ivchange{n}", n, 100 * (iv - h[0]["iv"]), f"{n}日同月移动平值隐波变化，波动率点")
    return dict(
        payload=dict(
            symbol=code,
            as_of=cut,
            day=a["day"],
            dates=window,
            expiry=a["expiry"],
            horizon="四个收盘点间三段，非从资料日开始",
            frozen_iv_pct=100 * iv,
            bands=b,
            units="价格对数百分数，波动率点；所有边界归中间档",
            facts=facts,
        ),
        baseline=prior,
        strike=a["strike"],
    )


def prepare(db, cal, metal, cut):
    prior, days, deadline = plan_days(cal, cut, metal)
    code, expiry = choose(db, metal, prior[-1], days[-1], cut)
    n, at = term(cal, prior[-1], expiry)
    rem, known = term(cal, days[-1], expiry)
    require(n and rem and max(at, known) <= cut, "missing term")
    history = [snapshot(db, code, expiry, d, n + 20 - i, cut) for i, d in enumerate(prior)]
    return dict(history=history, deadline=deadline, remaining=rem, **design(history, days, cut))


def freeze(root):
    from ..finance_policy import read_policy

    cut = feedback.stamp()
    today = clock(cut).date()

    def day(n):
        return (today + dt.timedelta(days=n)).strftime("%Y%m%d")

    with closing(_connect("SHFE_OPTIONS")) as db:
        require(db.execute("pragma query_only").fetchone()[0] == 1, "not read only")
        cal = calendar(db, day(-65), day(130))
        arms = {m: prepare(db, cal, m, cut) for m in UNIVERSE}
    model = read_policy()[0][0]
    require(len(model) == 2, "policy")
    plan = dict(
        rule=RULE,
        source=pins(),
        primary=list(model),
        cut=cut,
        arms=arms,
        calendar=cal,
        template=digest(encoded([pr.SYSTEM, pr.schema(arms["CU"]["payload"])])),
    )
    root = feedback.folder(root)
    root.mkdir(parents=True, exist_ok=True)
    return write_once(root / "design.json", plan)


def verify_plan(plan, now, *, live=False):
    require(
        plan["rule"] == RULE and plan["source"] == pins() and set(plan["arms"]) == set(UNIVERSE),
        "protocol drift",
    )
    cal = plan["calendar"]
    cut = plan["cut"]
    require(cut <= now, "future cutoff")
    for m, x in plan["arms"].items():
        days, window, deadline = plan_days(cal, cut, m)
        h = x["history"]
        p = x["payload"]
        require(
            [y["day"] for y in h] == days and p["symbol"][:2] == m and x["deadline"] == deadline,
            "date or scope",
        )
        require(
            term(cal, window[-1], p["expiry"])[0] == x["remaining"] > 0
            and term(cal, days[-1], p["expiry"])[0] == h[-1]["n"],
            "expiry",
        )
        for k, v in design(h, window, cut).items():
            require(x[k] == v, "changed " + k)
        if live:
            require(
                now < deadline
                and (clock(now) - clock(cut)).total_seconds() <= 3600
                and plan_days(cal, now, m)[:2] == (days, window),
                "stale or opened",
            )


def register(root, pin):
    from ..finance_policy import read_policy

    root = feedback.folder(root)
    plan = read_pin(root / "design.json", pin)
    start = feedback.stamp()
    require(
        plan["template"] == digest(encoded([pr.SYSTEM, pr.schema(plan["arms"]["CU"]["payload"])])),
        "template drift",
    )
    verify_plan(plan, start, live=True)
    require(list(read_policy()[0][0]) == plan["primary"], "primary drift")
    # Do not accept a user-constructed historical packet as a prospective decision.
    with closing(_connect("SHFE_OPTIONS")) as db:
        for m, arm in plan["arms"].items():
            require(prepare(db, plan["calendar"], m, plan["cut"]) == arm, "changed input vintage")
    write_once(root / "started.json", dict(start=start, design=pin))
    refs = {}
    for metal in UNIVERSE:
        arm = plan["arms"][metal]
        now = feedback.stamp()
        require(now < arm["deadline"], "open")
        answer = pr.ask(arm["payload"], plan["primary"][1])
        done = feedback.stamp()
        ref = feedback.write(
            root, dict(kind="forecast3", metal=metal, design=pin, start=now, recorded=done, answer=answer)
        )
        refs[metal] = ref
    end = feedback.stamp()
    verify_plan(plan, end, live=True)
    return write_once(
        root / "seal.json", dict(design=pin, start=start, sealed=end, refs=refs, execution_allowed=False)
    )


def verify(root, pin):
    root = feedback.folder(root)
    seal = read_pin(root / "seal.json", pin)
    plan = read_pin(root / "design.json", seal["design"])
    now = feedback.stamp()
    require(
        seal["execution_allowed"] is False
        and set(seal["refs"]) == set(UNIVERSE)
        and plan["cut"] <= seal["start"] <= seal["sealed"] <= now,
        "chronology",
    )
    verify_plan(plan, seal["sealed"], live=True)
    require(
        json.loads((root / "started.json").read_bytes()) == dict(start=seal["start"], design=seal["design"]),
        "start marker",
    )
    answer = {}
    for metal, ref in seal["refs"].items():
        r = feedback.read(root, "forecast3", ref)
        p = plan["arms"][metal]["payload"]
        a = r["answer"]
        (ev,) = a["attempts"]
        require(
            r["metal"] == metal
            and r["design"] == seal["design"]
            and seal["start"] <= r["start"] <= r["recorded"] <= seal["sealed"],
            "wrong record",
        )
        require(
            a["input_hash"] == digest(encoded(p))
            and not a["execution_allowed"]
            and a["decision"] == "ABSTAIN"
            and ev["attempt"] == 1
            and ev["version"] == pr.VERSION,
            "wrong request",
        )
        require(a["items"] == pr.validate(a["raw"], p), "changed probabilities")
        if ev["result"] == "provider_error":
            require(a["raw"] is None, "unverified")
        else:
            require(
                ev["model"] == ev["requested"] == plan["primary"][1]
                and ev["result"]
                == (
                    "validation_error" if any(x["status"] == "INVALID" for x in a["items"].values()) else "ok"
                ),
                "wrong route",
            )
        answer[metal] = a
    return plan, answer


def brier(p, j):
    require(
        len(p) == 3
        and all(type(x) in (int, float) and 0 <= x <= 1 for x in p)
        and abs(sum(p) - 1) < 1e-9
        and j in (0, 1, 2),
        "bad probability",
    )
    return sum((x - int(i == j)) ** 2 for i, x in enumerate(p))


def exposure(p):
    if p is None:
        return None
    d = p[2] - p[0]
    return 1 if d > 0.10000000001 else -1 if d < -0.10000000001 else 0


def hedge(arm, rows, cut, basis, side):
    p = arm["payload"]
    k = arm["strike"]
    code = p["symbol"]
    marks = []
    for day, x in zip(p["dates"], rows, strict=True):
        require(x["day"] == day and code == x["code"] and x["expiry"] == p["expiry"], "wrong path")
        require(set(x["legs"]) == set("CP"), "missing fixed pair " + day)
        current = dict(day=day, symbol=code, strike=k, basis=basis, F=x[basis])
        at = x["known"]
        for cp, y in x["legs"].items():
            require(y["code"] == f"{code}{cp}{k:g}.SHF" and positive(y["vol"]), "wrong fixed leg")
            current[cp] = y[basis]
            at = max(at, y["known"])
        current["known_at"] = at
        marks.append(current)
    return replay(
        code,
        k,
        p["dates"],
        arm["remaining"],
        marks,
        basis=basis,
        cutoff=cut,
        side=side,
        lots=RULE["lots"],
        option_fee=RULE["option_fee"],
        future_fee=RULE["future_fee"],
    )


def evaluate(arm, answer, rows, cut):
    p = arm["payload"]
    dates = p["dates"]
    require(len(dates) == 4 and dates == sorted(set(dates)) and stamp(dates[-1]) <= cut, "premature")
    for i, (d, x) in enumerate(zip(dates, rows, strict=True)):
        require(
            x["code"] == p["symbol"]
            and x["expiry"] == p["expiry"] > dates[-1]
            and x["day"] == d
            and x["n"] == arm["remaining"] + 3 - i
            and stamp(d) <= x["known"] <= cut,
            "path drift",
        )
    actual = measure(rows, p["frozen_iv_pct"] / 100)
    scores = {}
    issues = [s for x in rows for s in x["issues"]]
    for k, x in actual.items():
        item = answer["items"][k]
        prob = item["prob"]
        base = arm["baseline"][k]
        if x is None:
            scores[k] = None
            continue
        j = bucket(x, p["bands"][k])
        scores[k] = dict(
            value=x,
            label=j,
            baseline=brier(base, j),
            model=brier(prob, j) if prob is not None else None,
            prob=prob,
            prior=base,
            confidence=item["confidence"] if prob is not None else None,
        )
    paths = {}
    sides = dict(model=exposure(answer["items"]["rv"]["prob"]), baseline=exposure(arm["baseline"]["rv"]))
    if any(z["status"] != "FORECAST" for z in answer["items"].values()):
        issues.extend(
            "未预测 " + key + ": " + z["status"]
            for key, z in answer["items"].items()
            if z["status"] != "FORECAST"
        )
    for basis in ("close", "settle"):
        try:
            buy = hedge(arm, rows, cut, basis, 1)
            sell = hedge(arm, rows, cut, basis, -1)
            net: dict = {
                k: None if s is None else buy["net"] if s == 1 else sell["net"] if s == -1 else 0
                for k, s in sides.items()
            }
            paths[basis] = dict(
                buyer=buy,
                seller=sell,
                net=net,
                delta=None if net["model"] is None else net["model"] - net["baseline"],
            )
        except (ValueError, TypeError, ArithmeticError) as e:
            issues.append(basis + ": " + str(e)[:130])
            paths[basis] = None
    return dict(
        status="PARTIAL" if issues else "MEASURED",
        scores=scores,
        exposures=sides,
        paths=paths,
        issues=issues,
        observations=rows,
    )


def summary(results):
    out = {}
    for key in pr.AXES:
        eligible = [r["scores"][key] for r in results.values() if r.get("scores", {}).get(key)]
        pairs = [z for z in eligible if z["model"] is not None]
        cal = {}
        strength = {}
        for name in ("model", "baseline"):
            buckets = {}
            for z in pairs:
                prob = z["prob" if name == "model" else "prior"]
                top = max(prob)
                winner = prob.index(top)
                band = "<50%" if top < 0.5 else "50-70%" if top < 0.7 else ">=70%"
                buckets.setdefault(band, []).append((top, float(winner == z["label"])))
                if name == "model":
                    strength.setdefault(z["confidence"], []).append(z["model"])
            cal[name] = {
                k: dict(n=len(v), mean_probability=mean(a for a, b in v), hit_fraction=mean(b for a, b in v))
                for k, v in buckets.items()
            }
        out[key] = dict(
            total=len(results),
            observable=len(eligible),
            paired=len(pairs),
            model=mean(z["model"] for z in pairs) if pairs else None,
            baseline=mean(z["baseline"] for z in pairs) if pairs else None,
            baseline_all=mean(z["baseline"] for z in eligible) if eligible else None,
            calibration=cal,
            confidence_groups={k: dict(n=len(v), brier=mean(v)) for k, v in strength.items()},
        )
    return out


def score(root, pin):
    plan, answers = verify(root, pin)
    cut = feedback.stamp()
    results = {}
    for metal, arm in plan["arms"].items():
        p = arm["payload"]
        dates = p["dates"]
        code = p["symbol"]
        expiry = p["expiry"]
        if cut < stamp(dates[-1]):
            results[metal] = dict(status="PENDING", due=stamp(dates[-1]))
            continue
        try:
            with closing(_connect("SHFE_OPTIONS")) as db:
                cal = calendar(db, dates[0], expiry)
                n, t = term(cal, dates[0], expiry)
                require(
                    n == arm["remaining"] + 3
                    and t
                    and t <= cut
                    and sorted(k for k, v in cal.items() if v[0])[:4] == dates,
                    "calendar drift",
                )
                rows = [snapshot(db, code, expiry, d, n - i, cut, arm["strike"]) for i, d in enumerate(dates)]
            results[metal] = evaluate(arm, answers[metal], rows, cut)
        except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error, OSError) as e:
            results[metal] = dict(
                status="UNAVAILABLE", issues=[str(e)[:150] if type(e) is ValueError else type(e).__name__]
            )
    return dict(
        kind="assessment3",
        seal=pin,
        as_of=cut,
        results=results,
        summary=summary(results),
        execution_allowed=False,
    )


def render(report):
    lines = [
        "TradingAgents｜三交易日前向核验 · 收盘标记，非成交",
        "截至 " + report["as_of"] + "，Brier 越小越好，按同样本比较。",
    ]
    for k, label in zip(pr.AXES, ("价格", "RV 相对冻结IV", "同月IV变化")):
        q = report["summary"][k]
        line = f"{label}：可核 {q['observable']}/{q['total']}，配对 {q['paired']}"
        if q["paired"]:
            line += f"，模型 {q['model']:.4f} / 基准 {q['baseline']:.4f}"
        lines.append(line)
    for m, r in report["results"].items():
        if r["status"] == "PENDING":
            lines.append(m + " 未到期：" + r["due"])
            continue
        if r.get("scores"):
            data = r["scores"]

            def v(key):
                return "缺失" if not data[key] else f"{data[key]['value']:+.2f}"

            line = (
                f"{r['observations'][0]['code']} 价格 {v('price')}%｜RV差 {v('rv')} 点｜IV变动 {v('iv')} 点"
            )
            pnl = r["paths"]["close"]
            if pnl:
                z = pnl["net"]

                def fmt(s):
                    return "缺失" if s is None else f"{s:,.0f}"

                line += f"；跨式买方 {fmt(pnl['buyer']['net'])} 元；模型/基准对冲净额 {fmt(z['model'])}/{fmt(z['baseline'])} 元"
            lines.append(line)
        if r.get("issues"):
            lines.append(m + " 数据缺口：" + "；".join(r["issues"])[:320])
    return "\n".join(lines + ["小样本不能证明校准有效或具有交易优势。未调用模型、未下单。"])
