"""One-time, explicit Tushare repair import. Leave the production warehouse untouched."""

import argparse
import collections
import csv
import datetime as dt
import json
import time
from pathlib import Path


def now():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="microseconds")


def main():
    import tushare as ts

    api = ts.pro_api()
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--pilot", action="store_true")
    a = p.parse_args()
    out = a.out
    out.mkdir(exist_ok=True, parents=True)
    with a.baseline.open(encoding="utf-8-sig") as f:
        items = [r for r in csv.DictReader(f) if r["summary"] == "True"]
    jobs = collections.defaultdict(list)
    for row in items:
        if row["reason"] == "TUSHARE_CONTRACT_OR_DAY_MISSING":
            jobs[("fut_daily", row["contract"] + ".SHF")].append(row["date"])
        elif row["reason"] == "IV_LEG_COUNT_MISMATCH":
            jobs[("opt_daily", row["date"])].append(row["contract"])
    assert (
        sum(len(v) for (k, _), v in jobs.items() if k == "fut_daily") == 373
        and sum(len(v) for (k, _), v in jobs.items() if k == "opt_daily") == 55
    )

    def pull(method, key, params, need, select):
        file = out / (method + "_" + key + ".json")
        if file.exists():
            rec = json.loads(file.read_bytes())
            assert rec["args"] == params and rec["endpoint"] == method
            return len(rec["rows"])
        for trial in range(3):
            try:
                df = getattr(api, method)(**params)
                raw = json.loads(df.to_json(orient="records", force_ascii=False, double_precision=15))
                rows = [{k: r[k] for k in need} for r in raw if select(r)]
                assert rows
                obj = dict(endpoint=method, args=params, received=now(), source_count=len(raw), rows=rows)
                with file.open("x", encoding="utf8") as fo:
                    json.dump(obj, fo, ensure_ascii=False, sort_keys=True, allow_nan=False)
                return len(rows)
            except Exception as ex:
                if trial == 2:
                    print("MISSING", method, key, type(ex).__name__, flush=True)
                    return 0
                time.sleep(0.7)

    n = pull(
        "trade_cal",
        "SHFE",
        dict(exchange="SHFE", start_date="20221230", end_date="20230103"),
        ["exchange", "cal_date", "is_open", "pretrade_date"],
        lambda r: r["exchange"] == "SHFE",
    )
    print("trade_cal", n, flush=True)
    done = collections.Counter()
    errors = 0
    for (method, key), vals in sorted(jobs.items()):
        if a.pilot and done[method]:
            continue
        if method == "fut_daily":
            n = pull(
                method,
                key,
                dict(ts_code=key, start_date=min(vals), end_date=max(vals)),
                [
                    "ts_code",
                    "trade_date",
                    "close",
                    "settle",
                    "vol",
                    "oi",
                    "open",
                    "pre_close",
                    "pre_settle",
                    "high",
                    "low",
                    "amount",
                ],
                lambda r: r["ts_code"] == key,
            )
        else:
            n = pull(
                method,
                key,
                dict(trade_date=key, exchange="SHFE"),
                ["ts_code", "trade_date", "vol", "close", "settle"],
                lambda r: r["ts_code"][:6] in vals and r["trade_date"] == key,
            )
        done[method] += 1
        errors += int(not n)
        if sum(done.values()) % 10 == 0:
            print("done", dict(done), errors, flush=True)
    if not a.pilot:
        # A quote previously flagged for mixed basis can also lack the future cross-check.
        got = {
            (r["trade_date"], r["ts_code"])
            for fn in out.glob("fut_daily_*.json")
            for r in json.loads(fn.read_bytes())["rows"]
        }
        for row in items:
            d = row["date"]
            ticker = row["contract"] + ".SHF"
            if row["reason"] != "IV_PRICE_BASIS_MISMATCH" or d >= "20220923" or (d, ticker) in got:
                continue
            n = pull(
                "fut_daily",
                ticker + "_" + d,
                dict(ts_code=ticker, start_date=d, end_date=d),
                [
                    "ts_code",
                    "trade_date",
                    "close",
                    "settle",
                    "vol",
                    "oi",
                    "open",
                    "pre_close",
                    "pre_settle",
                    "high",
                    "low",
                    "amount",
                ],
                lambda r: r["ts_code"] == ticker and r["trade_date"] == d,
            )
            errors += int(not n)
    print("final", dict(done), errors, flush=True)
    if errors:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
