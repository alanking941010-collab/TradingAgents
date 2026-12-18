"""Read-only whole-universe SHFE close IV reconciliation. One row per date, metal and delivery."""

import argparse
import collections
import csv
import datetime as dt
import json
import math
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research.iv_verification import FIELDS, UNIVERSE, assess, calendar, old_check
from tradingagents.local_research.request import CST, clock
from tradingagents.local_research.store import _connect, _stamp


def audit(out, asof):
    out = out.resolve()
    if out.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("output outside project")
    out.mkdir(parents=True, exist_ok=False)
    cut = clock(asof).isoformat()
    start = dt.datetime.now(CST).isoformat(timespec="seconds")
    if cut > start:
        raise ValueError("future audit")
    marks = ",".join("?" for _ in UNIVERSE)
    totals = collections.Counter()
    reasons = collections.Counter()
    allrows = []
    counts = {key: collections.Counter() for key in UNIVERSE}
    with closing(_connect("SHFE_OPTIONS")) as db, closing(_connect("TUSHARE")) as tu:
        assert all(c.execute("pragma query_only").fetchone()[0] == 1 for c in (db, tu))
        for c, tab in ((db, "option_contracts"), (tu, "raw_opt_basic")):
            known = {
                x[0]
                for x in c.execute(f"select distinct substr(ts_code,1,2) from {tab} where exchange='SHFE'")
            }
            extra = known - set(UNIVERSE) - {"BR", "BU", "FU", "OP", "RU", "SP"}
            if extra:
                raise ValueError(("unclassified SHFE products", sorted(extra)))
        # Set-based join below and on-demand selection must cover identical legs.
        if db.execute(
            "select 1 from option_contracts where exchange='SHFE' and (substr(ts_code,1,6)<>underlying_symbol or substr(ts_code,1,2)<>metal) limit 1"
        ).fetchone():
            raise ValueError("contract metadata mismatch; cannot batch safely")
        summaries = {
            (x["trade_date"], x["metal"], x["underlying_symbol"]): dict(x)
            for x in db.execute(f"select * from v_cst_iv_rv_spread where metal in ({marks})", UNIVERSE)
        }
        assert (
            len(summaries)
            == db.execute(f"select count(*) from iv_rv_spread where metal in ({marks})", UNIVERSE).fetchone()[
                0
            ]
        )
        cal = calendar(db, "19910101", "20991231")
        first = min(k[0] for k in summaries)
        print("summary keys", len(summaries), "start", first, flush=True)
        raw = {
            tuple(x[:3]): x[3]
            for x in db.execute(
                f"select o.trade_date,c.metal,c.underlying_symbol,count(*) from option_daily o join option_contracts c on c.ts_code=o.ts_code where c.metal in ({marks}) and c.exchange='SHFE' group by 1,2,3",
                UNIVERSE,
            )
        }
        expected = db.execute(
            f"select count(*) from option_daily where substr(ts_code,1,2) in ({marks})", UNIVERSE
        ).fetchone()[0]
        if sum(raw.values()) != expected:
            raise ValueError("unmapped quote coverage")
        dates = sorted({x[0] for x in raw.keys() | summaries.keys()})
        print("raw groups", len(raw), "dates", len(dates), flush=True)

        def process(key, legs, fut, tuf):
            d, m, symbol = key
            summary = summaries[key]
            stat = counts[m]
            stat["summaries"] += 1
            pre = old_check(summary, legs)
            stat["old_pass"] += int(pre)
            stat["raw_legs_in_summary_groups"] += raw.get(key, 0)
            current = assess(summary, legs, fut, cal, cut, "review")
            deadline = d[:4] + "-" + d[4:6] + "-" + d[6:] + "T23:59:59+08:00"
            strict = assess(summary, legs, fut, cal, min(cut, deadline), "strict")

            def ext_check(result, limit):
                if not result["verified"]:
                    return
                error = None
                if not tuf:
                    error = "TUSHARE_CONTRACT_OR_DAY_MISSING"
                elif not _stamp(tuf["ts_at"]) or _stamp(tuf["ts_at"]) > limit:
                    error = "IV_VERSION_UNAVAILABLE:tushare"
                elif not tuf["close"] or not math.isclose(
                    tuf["close"], summary["forward"], abs_tol=1e-8, rel_tol=0
                ):
                    error = "FORWARD_CLOSE_MISMATCH"
                if error:
                    result["verified"] = False
                    result["reason_codes"].append(error)
                else:
                    result["known_at"] = max(result["known_at"], _stamp(tuf["ts_at"]))

            ext_check(current, cut)
            ext_check(strict, min(cut, deadline))
            good = current["verified"]
            why = current["reason_codes"]
            main = "PASS" if good else why[0]
            for k, i in [
                ("old_and_new", pre and good),
                ("recovered", not pre and good),
                ("newly_blocked", pre and not good),
                ("both_blocked", not pre and not good),
                ("review_pass", good),
                ("blocked", not good),
                ("strict_pass", strict["verified"]),
                ("eligible", summary["term_validity"] == "ok"),
            ]:
                stat[k] += int(i)
            reasons[main] += 1
            allrows.append(
                dict(
                    date=d,
                    metal=m,
                    contract=symbol,
                    raw_quotes=raw.get(key, 0),
                    summary=True,
                    validity=summary["term_validity"],
                    old_pass=pre,
                    review_pass=good,
                    strict_pass=strict["verified"],
                    reason=main,
                    reasons=";".join(why),
                    strict_reason=";".join(strict["reason_codes"]),
                    published_at=summary["calc_at_cst"],
                    inputs_known_at=current.get("known_at", ""),
                    term=summary["term_trading_days"],
                    forward=summary["forward"],
                    stored_iv=summary["atm_iv"],
                    calculated_iv=current.get("recomputed_iv", ""),
                    legs=summary["atm_legs"],
                    volume=summary["atm_volume"],
                )
            )

        for (d, m, symbol), n in raw.items():
            counts[m]["raw_quotes"] += n
            counts[m]["raw_groups"] += 1
            if (d, m, symbol) not in summaries:
                counts[m]["no_summary"] += 1
                allrows.append(
                    dict(
                        date=d,
                        metal=m,
                        contract=symbol,
                        raw_quotes=n,
                        summary=False,
                        reason="NO_PUBLISHED_ATM",
                    )
                )
        # Read in date blocks. The source publishes a selected delivery, not every quoted month.
        for i in range(0, len(dates), 45):
            lo = dates[i]
            hi = dates[min(i + 44, len(dates) - 1)]
            keys = [key for key in summaries if lo <= key[0] <= hi]
            groups = collections.defaultdict(list)
            q = f"SELECT {FIELDS} FROM v_cst_option_daily o join v_cst_option_contracts c on c.ts_code=o.ts_code join iv_rv_spread a on a.trade_date=o.trade_date and a.metal=c.metal and a.underlying_symbol=c.underlying_symbol where o.trade_date between ? and ? and o.vol>0 and c.metal in ({marks})"
            for x in db.execute(q, (lo, hi, *UNIVERSE)):
                groups[(x["trade_date"], x["metal"], x["underlying_symbol"])].append(dict(x))
            fut = {
                (x["trade_date"], x["ts_code"]): dict(x)
                for x in db.execute(
                    "select trade_date,ts_code,close,updated_at_cst from v_cst_futures_daily where trade_date between ? and ?",
                    (lo, hi),
                )
            }
            other = {}
            for symbol in {k[2] for k in keys}:
                for x in tu.execute(
                    "select trade_date,ts_code,close,_ingested_at_cst ts_at from v_cst_raw_fut_daily where ts_code=? and trade_date between ? and ?",
                    (symbol + ".SHF", lo, hi),
                ):
                    k = (x["trade_date"], x["ts_code"])
                    assert k not in other
                    other[k] = dict(x)
            for k in keys:
                marker = (k[0], k[2] + ".SHF")
                process(k, groups[k], fut.get(marker), other.get(marker))
            if i % 225 == 0:
                print(hi, "summary checks", sum(reasons.values()), flush=True)
        assert (
            len(allrows)
            == len(set(raw) | set(summaries))
            == len({(x["date"], x["metal"], x["contract"]) for x in allrows})
        )
        assert sum(reasons.values()) == len(summaries)
        for m, v in counts.items():
            totals.update(v)
        for stat in counts.values():
            for column in totals:
                stat.setdefault(column, 0)
        assert (
            totals["review_pass"] + totals["blocked"] == len(summaries)
            and totals["old_and_new"] + totals["recovered"] == totals["review_pass"]
            and totals["old_and_new"] + totals["newly_blocked"] == totals["old_pass"]
        )
        assert totals["raw_quotes"] == sum(x["raw_quotes"] for x in allrows)
    columns = list(next(x for x in allrows if x["summary"]))
    with (out / "contract_days.csv").open("x", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        w.writerows(sorted(allrows, key=lambda x: (x["date"], x["metal"], x["contract"])))
    report = dict(
        started=start,
        completed=dt.datetime.now(CST).isoformat(timespec="seconds"),
        as_of=cut,
        first=dates[0],
        last=dates[-1],
        days=len(dates),
        groups=len(allrows),
        totals=totals,
        products=counts,
        reasons=reasons,
        readonly=True,
    )
    (out / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print("PASS", json.dumps({k: report[k] for k in ["groups", "totals", "reasons"]}), flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--as-of", required=True)
    a = p.parse_args()
    audit(a.out, a.as_of)
