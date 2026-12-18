"""Capture and read native SHFE IV vintages without writing to the source stores."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from contextlib import closing

from tradingagents.local_research import iv_history as iv
from tradingagents.local_research.store import _connect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    cmd = parser.add_subparsers(dest="action", required=True)
    cap = cmd.add_parser("capture")
    cap.add_argument("--sources", required=True, type=Path)
    cap.add_argument("--start")
    cap.add_argument("--end")
    cap.add_argument("--recent", type=int)
    sub = cmd.add_parser("query")
    sub.add_argument("contract")
    sub.add_argument("--day", required=True)
    sub.add_argument("--cutoff", required=True)
    sub.add_argument("--basis", choices=["close", "settle", "both"], default="both")
    sub.add_argument("--mode", choices=["strict", "review"], default="strict")
    sub.add_argument("--details", action="store_true")
    args = parser.parse_args()
    if args.action == "capture":
        if args.recent:
            if args.start or args.end or args.recent < 1:
                parser.error("choose recent or an explicit interval")
            with closing(_connect("SHFE_OPTIONS")) as db:
                days = [
                    x[0]
                    for x in db.execute(
                        "select distinct trade_date from option_daily order by trade_date desc limit ?",
                        (args.recent,),
                    )
                ]
            if not days:
                raise ValueError("no options")
            args.start, args.end = days[-1], days[0]
        if not args.start or not args.end:
            parser.error("specify --recent or --start and --end")
        report = iv.capture(args.db, args.sources, args.start, args.end)
    else:
        v = iv.lookup(args.db, args.contract, args.day, args.cutoff, args.mode == "strict")
        if not v:
            print(json.dumps(dict(status="NO_VERSION_VISIBLE", mode=args.mode)))
            return 2
        d = v["data"]
        series = {}
        report = dict(
            symbol=d["symbol"],
            day=d["day"],
            known_at=v["known_at"],
            digest=v["digest"],
            mode=args.mode,
            sessions=d["sessions"],
            expiry=d["expiry"],
            series=series,
            reference_source=d["reference_source"],
        )
        for basis in ["close", "settle"] if args.basis == "both" else [args.basis]:
            val = iv.value(d, basis)
            if val != d["series"][basis]:
                raise ValueError("derived IV differs")
            series[basis] = {k: x for k, x in val.items() if args.details or k != "legs"}
            series[basis]["contracts"] = len(val["legs"])
        report["status"] = "OK" if all(item["valid"] for item in series.values()) else "LIMITED"
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
