"""Exchange sessions and visibility. Never synthesize a weekday calendar."""

from contextlib import closing
from datetime import date, datetime, timedelta


def ymd(value):
    if not isinstance(value, str):
        raise ValueError("date required")
    return (
        date.fromisoformat(value).strftime("%Y%m%d")
        if "-" in value
        else datetime.strptime(value, "%Y%m%d").strftime("%Y%m%d")
    )


def after(d, n=1):
    return (datetime.strptime(ymd(d), "%Y%m%d") + timedelta(days=n)).strftime("%Y%m%d")


def sessions(db, start, end, cutoff=None):
    start, end = ymd(start), ymd(end)
    if end < start:
        raise ValueError("reversed dates")
    if start == end:
        return []
    names = {
        r[0]
        for r in db.execute(
            "select name from sqlite_master where name in ('v_cst_trade_calendar','raw_trade_cal','trade_calendar')"
        )
    }
    if "v_cst_trade_calendar" in names:
        table = "v_cst_trade_calendar"
        extra = ",updated_at_cst"
    elif "raw_trade_cal" in names:
        table = "raw_trade_cal"
        extra = ""
    elif "trade_calendar" in names:
        table = "trade_calendar"
        extra = ""
    else:
        raise ValueError("SHFE calendar unavailable")
    rows = db.execute(
        f"select cal_date,is_open{extra} from {table} where exchange='SHFE' and cal_date>? and cal_date<=? order by cal_date",
        (start, end),
    ).fetchall()
    from tradingagents.local_research.store import _stamp

    expected = after(start)
    opened = []
    for row in rows:
        if row[0] != expected or row[1] not in (0, 1):
            raise ValueError("SHFE calendar gap or duplicate")
        if cutoff and extra and (not _stamp(row[2]) or _stamp(row[2]) > cutoff):
            raise ValueError("SHFE calendar version unavailable")
        if row[1]:
            opened.append(row[0])
        expected = after(expected)
    if expected != after(end):
        raise ValueError("SHFE calendar coverage incomplete")
    return opened


def term(d, expiry, forward=0):
    from tradingagents.local_research import active_request

    from .data_loader import connect_shfe_ro

    scope = active_request()
    if int(forward) != forward or forward < 0:
        raise ValueError("invalid session shock")
    with closing(connect_shfe_ro()) as db:
        n = len(sessions(db, d, expiry, scope["as_of"] if scope else None))
    return max(n - forward, 0) / 252
