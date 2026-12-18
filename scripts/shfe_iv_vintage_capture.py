"""Capture on native Windows after the daily warehouse runs. No network or model calls."""

import datetime as dt
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path("E:/cautious_twinkle/projects/TradingAgents")
VAULT = Path("E:/curious_twinkle/research/TradingAgents/iv_history")


def main():
    if sys.platform != "win32":
        raise RuntimeError("native Windows single writer only")
    sys.path.insert(0, str(ROOT))
    from tradingagents.local_research.iv_history import CST, capture
    from tradingagents.local_research.store import _connect

    instant = dt.datetime.now(CST)
    today = instant.strftime("%Y%m%d")
    dest = VAULT / "vintages.sqlite3"
    if not dest.is_file() or not (VAULT / "source" / "trade_cal_SHFE.json").is_file():
        raise RuntimeError("missing existing IV archive or source receipts")
    with closing(_connect("SHFE_OPTIONS")) as c:
        dates = [
            x[0]
            for x in c.execute(
                "select distinct trade_date from option_daily where trade_date<=? order by trade_date desc limit 12",
                (today,),
            )
        ]
    if not dates:
        raise RuntimeError("no SHFE source data")
    with closing(sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)) as c:
        c.execute("pragma query_only=on")
        row = c.execute("select max(day) from versions").fetchone()[0]
    if not row:
        raise RuntimeError("empty baseline")
    # Include the last checkpoint after an outage; a weekend sweep also revisits older corrections.
    start = "20220505" if instant.weekday() == 6 and instant.hour < 12 else min(row, dates[-1])
    result = capture(dest, VAULT / "source", start, dates[0])
    with closing(sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)) as c:
        c.execute("pragma query_only=on")
        receipt = c.execute("select metadata from batches where finished=?", (result["finished"],)).fetchone()
        n = c.execute("select count(*) from versions where day=?", (dates[0],)).fetchone()[0]
    if not receipt or json.loads(receipt[0]) != result or not n or result["latest"] != dates[0]:
        raise RuntimeError("incomplete IV capture")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
