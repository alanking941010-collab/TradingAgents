"""Independent sample reconstruction and falsification of a delayed-return forecast."""

import datetime as dt
import math
import statistics as stats
from decimal import Decimal as D

from .identity import digest, encoded
from .request import clock, day

SPEC = dict(
    symbol="600183.SH",
    start="20260801",
    stop="20261216",
    split="20261125",
    lag=8,
    feature_days=5,
    decision_time="16:00:00",
    alpha=1.0,
    unit="decimal",
    target="next_session_open_to_close",
    hypothesis="Delayed five-session return improves next-session intraday RMSE over zero.",
    falsifier="Reject if test RMSE is not lower than zero, either half fails, or one deletion reverses improvement.",
)


def samples(observations, spec=SPEC):
    if spec != SPEC:
        raise ValueError("unregistered design")
    dates = observations["calendar"]
    if not dates or not all(day(x) == x and spec["start"] <= x <= spec["stop"] for x in dates):
        raise ValueError("calendar boundaries")
    rows = observations["quotes"]
    asof = clock(observations["as_of"])
    if (
        observations["symbol"] != spec["symbol"]
        or dates != sorted(set(dates))
        or dates != [x["date"] for x in rows]
        or dates[-1] != spec["stop"]
        or spec["split"] not in dates
    ):
        raise ValueError("calendar mismatch")
    for row in rows:
        if clock(row["observed"]).strftime("%Y%m%d%H%M%S") < row["date"] + "150000":
            raise ValueError("quote predates close")
        if (
            not all(math.isfinite(row[k]) and row[k] > 0 for k in ("open", "close", "pre_close"))
            or clock(row["observed"]) > asof
        ):
            raise ValueError("invalid or late quote")
    train = []
    test = []
    skipped = []
    for i in range(12, len(rows) - 1):
        x = rows[i - 12 : i - 7]
        d = dates[i]
        nxt = rows[i + 1]
        cut = clock(dt.datetime.strptime(d, "%Y%m%d").strftime("%Y-%m-%dT16:00:00+08:00"))
        if max(clock(v["observed"]) for v in x) > cut:
            skipped.append([d, "late input"])
            continue
        if d < spec["split"] and (
            nxt["date"] >= spec["split"] or clock(nxt["observed"]).strftime("%Y%m%d") >= spec["split"]
        ):
            skipped.append([d, "purged label"])
            continue
        a = math.prod(v["close"] / v["pre_close"] for v in x) - 1
        (train if d < spec["split"] else test).append([d, nxt["date"], a, nxt["close"] / nxt["open"] - 1])
    if len(train) < 20 or len(test) < 10 or train[-1][1] >= test[0][0]:
        raise ValueError("insufficient or overlapping split")
    return train, test, skipped


def audit(observations, metrics, predictions):
    # Recheck provenance before recomputing the model by a different formula.
    samples(observations)
    if metrics["design"] != SPEC or metrics["input_digest"] != digest(encoded(observations)):
        raise ValueError("experiment identity")
    calendar = observations["calendar"]
    index = {r["date"]: r for r in observations["quotes"]}
    train = []
    test = []
    if (
        calendar != sorted(set(calendar))
        or sorted(index) != calendar
        or len(index) != len(observations["quotes"])
        or observations["symbol"] != "600183.SH"
        or calendar[-1] != "20261216"
    ):
        raise ValueError("invalid observations")
    for n, d in enumerate(calendar[:-1]):
        if n < 12:
            continue
        subset = [index[calendar[n - j]] for j in range(8, 13)]
        target = index[calendar[n + 1]]
        available = max(clock(o["observed"]) for o in subset)
        if available.strftime("%Y%m%d%H%M%S") > d + "160000":
            continue
        if clock(target["observed"]) > clock(observations["as_of"]):
            raise ValueError("target vintage")
        if d < "20261125" and max(target["date"], clock(target["observed"]).strftime("%Y%m%d")) >= "20261125":
            continue
        feature = math.prod(D(str(r["close"])) / D(str(r["pre_close"])) for r in subset) - 1
        (train if d < "20261125" else test).append(
            (d, target["date"], float(feature), float(D(str(target["close"])) / D(str(target["open"])) - 1))
        )
    if len(train) < 20 or len(test) < 10 or train[-1][1] >= test[0][0] or len(test) != len(predictions):
        raise ValueError("invalid split")
    xs = [r[2] for r in train]
    ys = [r[3] for r in train]
    mu = stats.fmean(xs)
    mean = stats.fmean(ys)
    slope = stats.linear_regression(xs, ys).slope * len(xs) / (len(xs) + 1)
    gains = []
    errors = []
    actual = []
    for (d, t, x, y), pred in zip(test, predictions):
        fitted = mean + (x - mu) * slope
        if (
            [d, t] != pred[:2]
            or not math.isclose(y, pred[2], abs_tol=1e-11)
            or not math.isclose(fitted, pred[3], abs_tol=1e-11)
        ):
            raise ValueError("prediction mismatch")
        errors.append(fitted - y)
        actual.append(y)
        gains.append(y * y - (fitted - y) ** 2)
    rms = lambda xs: math.sqrt(stats.fmean(x * x for x in xs))
    recalculated = dict(
        rmse=rms(errors),
        baseline_rmse=rms(actual),
        mae=stats.fmean(map(abs, errors)),
        train_n=len(train),
        test_n=len(test),
        mean_baseline_rmse=rms([y - mean for y in actual]),
    )
    if any(not math.isclose(metrics[k], v, abs_tol=1e-12) for k, v in recalculated.items()) or [
        metrics["last_train_label"],
        metrics["first_test"],
        metrics["last_label"],
    ] != [train[-1][1], test[0][0], test[-1][1]]:
        raise ValueError("metric or label mismatch")
    mid = len(gains) // 2
    halves = [stats.fmean(gains[:mid]), stats.fmean(gains[mid:])]
    worst = min((math.fsum(gains) - g) / (len(gains) - 1) for g in gains)
    return dict(
        **recalculated,
        half_mse_gains=halves,
        worst_leave_one_out_gain=worst,
        verdict="REJECTED" if min(*halves, worst) <= 0 else "PROVISIONAL",
        evidence_digest=digest(encoded([metrics, predictions])),
        method="independent Decimal reconstruction and analytical standardized univariate ridge; no trading execution",
    )


def snapshot(as_of):
    from contextlib import closing

    from .store import _connect, _ts

    r = {"as_of": clock(as_of).isoformat(), "trade_date": SPEC["stop"]}
    with closing(_connect("TUSHARE")) as db:
        dates = [
            v[0]
            for v in db.execute(
                "select cal_date from raw_trade_cal where exchange='SSE' and is_open=1 and cal_date between ? and ? order by cal_date",
                (SPEC["start"], SPEC["stop"]),
            )
        ]
        raw = _ts(db, r, "daily", "open,close,pre_close", SPEC["symbol"], len(dates) + 1)
    q = [
        dict(
            date=v["trade_date"],
            observed=v["known_at"],
            open=v["open"],
            close=v["close"],
            pre_close=v["pre_close"],
        )
        for v in reversed(raw)
        if v["trade_date"] >= SPEC["start"]
    ]
    result = dict(symbol=SPEC["symbol"], calendar=dates, quotes=q, as_of=r["as_of"])
    samples(result)
    return result


def attach(path, p):
    import json
    from pathlib import Path

    root = Path(path)
    load = lambda name: json.loads((root / name).read_bytes())
    bundle = load("evidence.json")
    obs = load("observations.json")
    metrics = load("metrics.json")
    predictions = load("predictions.json")
    if (
        p.get("modules") != ["equity"]
        or p.get("symbol") != SPEC["symbol"]
        or p.get("relation")
        or p["status"] == "NEEDS_INPUT"
        or p["trade_date"] < SPEC["stop"]
        or clock(p["as_of"]) < clock(bundle["reviewed_at"])
        or clock(bundle["reviewed_at"]) < clock(obs["as_of"])
    ):
        raise ValueError("experiment scope or time mismatch")
    if snapshot(obs["as_of"]) != obs:
        raise ValueError("source version changed")
    samples(obs)
    review = audit(obs, metrics, predictions)
    from .feedback import stamp

    if (
        bundle.get("status") != "analyzed"
        or clock(bundle["reviewed_at"]) > clock(stamp())
        or review != bundle["review"]
        or not bundle["cpu_job"].startswith("cpu-")
    ):
        raise ValueError("unverified experiment")
    return dict(
        review,
        reviewed_at=bundle["reviewed_at"],
        hypothesis=SPEC["hypothesis"],
        falsifier=SPEC["falsifier"],
        use="research_only",
        scope=SPEC["symbol"],
        cpu_job=bundle["cpu_job"],
    )
