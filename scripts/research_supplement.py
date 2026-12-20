"""Private-free, offline research supplement: static source vault and dated public markets."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research import direct_industry as industry
from tradingagents.local_research import execution_replay as replay
from tradingagents.local_research import feedback
from tradingagents.local_research.identity import digest, encoded
from tradingagents.local_research.request import clock


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--sources", type=Path)
    ap.add_argument("--pin")
    ap.add_argument("--as-of", required=True)
    ap.add_argument("--day", required=True)
    ap.add_argument("--dates", nargs="+")
    ap.add_argument("--book", type=Path)
    ap.add_argument("--contract", action="append")
    args = ap.parse_args()
    root = feedback.folder(args.out)
    root.mkdir(exist_ok=False, parents=True)
    result: dict
    if args.sources:
        if not args.pin or args.contract or args.book or args.dates:
            ap.error("separate source and market runs; pin required")
        result = industry.load(args.sources, args.day, args.as_of, args.pin)
    else:
        if (
            not args.dates
            or args.dates[-1] != args.day
            or not args.contract
            or len(set(args.contract)) != len(args.contract)
        ):
            ap.error("specify unique contracts and all consecutive sessions incl day")
        if args.book and len(args.contract) != 1:
            ap.error("one contract per external book")
        book = json.loads(args.book.read_bytes()) if args.book else None
        cut = clock(args.as_of).isoformat()
        result = dict(
            paths={}, execution_allowed=False, book_sha256=digest(encoded(book)) if book else None, curves={}
        )
        for code in args.contract:
            result["paths"][code] = replay.audit_market(code, args.dates, cut, book)
            result["curves"][code] = replay.market_curve(code, args.day, cut)
    path = root / "result.json"
    path.write_bytes(encoded(result))
    assert path.read_bytes() == encoded(result)
    print(path, digest(path.read_bytes()))


if __name__ == "__main__":
    main()
