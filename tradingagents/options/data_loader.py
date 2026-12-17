"""Read-only loader for Alan's local SHFE options warehouse."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from tradingagents.dataflows import local_paths
from tradingagents.options.models import OptionChainSnapshot, OptionQuote

from .sessions import after, sessions, ymd

SHFE_OPTIONS_DB_ENV = local_paths.SHFE_OPTIONS_DB_ENV
DEFAULT_SHFE_OPTIONS_DB = local_paths.DEFAULT_SHFE_OPTIONS_DB

_ALIASES = {
    "cu": "CU",
    "copper": "CU",
    "铜": "CU",
    "hg": "CU",
    "au": "AU",
    "gold": "AU",
    "黄金": "AU",
    "gc": "AU",
    "ag": "AG",
    "silver": "AG",
    "白银": "AG",
    "si": "AG",
    "al": "AL",
    "aluminum": "AL",
    "aluminium": "AL",
    "铝": "AL",
    "zn": "ZN",
    "zinc": "ZN",
    "锌": "ZN",
    "ni": "NI",
    "nickel": "NI",
    "镍": "NI",
    "pb": "PB",
    "lead": "PB",
    "铅": "PB",
    "sn": "SN",
    "tin": "SN",
    "锡": "SN",
    "ao": "AO",
    "alumina": "AO",
    "氧化铝": "AO",
}


def normalize_product(symbol: str) -> str:
    raw = (symbol or "").strip()
    key = raw.lower().replace(".shf", "")
    key_no_digits = "".join(ch for ch in key if not ch.isdigit()) or key
    return _ALIASES.get(key_no_digits, key_no_digits.upper())


def format_ymd(date_str: str | None) -> str | None:
    if not date_str:
        return None
    s = str(date_str).strip().replace("-", "")
    return s if len(s) == 8 and s.isdigit() else str(date_str)


def format_iso(date_str: str | None) -> str | None:
    if not date_str:
        return None
    s = str(date_str)
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s


def shfe_db_path() -> str:
    return local_paths.shfe_options_db_path()


def connect_shfe_ro(path: str | None = None) -> sqlite3.Connection:
    db_path = Path(path or shfe_db_path())
    if not db_path.exists():
        raise FileNotFoundError(f"SHFE options database not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=15)
    con.execute("PRAGMA query_only=ON")
    con.row_factory = sqlite3.Row
    return con


def _columns(con: sqlite3.Connection, table_or_view: str) -> set[str]:
    return {row[1] for row in con.execute(f"PRAGMA table_info({table_or_view})").fetchall()}


def _table_exists(con: sqlite3.Connection, table_or_view: str) -> bool:
    row = con.execute(
        "select 1 from sqlite_master where name=? and type in ('table','view') limit 1",
        (table_or_view,),
    ).fetchone()
    return row is not None


def _latest_trade_date(
    con: sqlite3.Connection,
    product: str,
    trade_date: str | None,
    date_mode: str,
) -> tuple[str, bool]:
    if trade_date:
        ymd = format_ymd(trade_date)
        if date_mode == "exact":
            row = con.execute(
                """
                select trade_date
                from vw_shfe_option_chain_latest
                where upper(metal)=? and trade_date=?
                limit 1
                """,
                (product, ymd),
            ).fetchone()
        elif date_mode == "asof":
            row = con.execute(
                """
                select max(trade_date) as trade_date
                from vw_shfe_option_chain_latest
                where upper(metal)=? and trade_date<=?
                """,
                (product, ymd),
            ).fetchone()
        else:
            raise ValueError("date_mode must be 'exact' or 'asof' when trade_date is provided")
    else:
        row = con.execute(
            """
            select max(trade_date) as trade_date
            from vw_shfe_option_chain_latest
            where upper(metal)=?
            """,
            (product,),
        ).fetchone()
        ymd = None
    if not row or not row["trade_date"]:
        if trade_date and date_mode == "exact":
            raise ValueError(f"No exact trade_date match found for {product} trade_date={trade_date!r}")
        raise ValueError(f"No SHFE option chain rows found for {product} trade_date={trade_date!r}")
    resolved = row["trade_date"]
    return resolved, bool(ymd and resolved != ymd)


def _query_options(
    con: sqlite3.Connection,
    product: str,
    trade_ymd: str,
    expiry: str | None,
) -> list[sqlite3.Row]:
    cols = _columns(con, "vw_shfe_option_chain_latest")
    volume_col = "volume" if "volume" in cols else "vol"
    oi_col = "open_interest" if "open_interest" in cols else "oi"
    has_view_bid_ask = "bid" in cols and "ask" in cols
    has_snapshot_bid_ask = _table_exists(con, "akshare_option_snapshot") and {
        "bid",
        "ask",
        "metal",
        "strike",
        "call_put",
        "contract_month",
    }.issubset(_columns(con, "akshare_option_snapshot"))
    filters = ["upper(o.metal)=?", "o.trade_date=?"]
    params: list[object] = [product, trade_ymd]
    if expiry:
        filters.append("o.maturity_date=?")
        params.append(format_ymd(expiry))
    if has_view_bid_ask:
        bid_select = "o.bid as bid"
        ask_select = "o.ask as ask"
        join_clause = ""
    elif has_snapshot_bid_ask:
        bid_select = "q.bid as bid"
        ask_select = "q.ask as ask"
        join_clause = """
        left join akshare_option_snapshot q
          on upper(q.metal)=upper(o.metal)
         and q.trade_date=o.trade_date
         and q.contract_month=substr(replace(upper(o.ts_code), '.SHF', ''), length(upper(o.metal)) + 1, 4)
         and abs(q.strike - o.strike) < 1e-9
         and upper(q.call_put)=upper(o.call_put)
        """
    else:
        bid_select = "null as bid"
        ask_select = "null as ask"
        join_clause = ""
    sql = f"""
        select o.trade_date, o.ts_code, o.metal, o.call_put, o.strike, o.maturity_date,
               o.underlying_symbol, o.close, o.settle,
               coalesce(o.{volume_col}, 0) as volume,
               coalesce(o.{oi_col}, 0) as open_interest,
               {bid_select},
               {ask_select}
        from vw_shfe_option_chain_latest o
        {join_clause}
        where {" and ".join(filters)}
        order by o.maturity_date, o.strike, o.call_put
    """
    return con.execute(sql, params).fetchall()


def _dated(con, product, requested, mode, expiry, month, cut):
    """Use the entire dated warehouse. Structured daily fixture tables are supported offline."""
    from tradingagents.local_research.store import _stamp

    con.create_function("observed", 1, _stamp, deterministic=True)
    full = _table_exists(con, "v_cst_option_daily") and _table_exists(con, "v_cst_option_contracts")
    if full:
        source = "v_cst_option_daily+v_cst_option_contracts"
        sql = """select o.trade_date,o.ts_code,c.metal,c.call_put,c.exercise_price as strike,c.maturity_date,c.underlying_symbol,o.close,o.settle,o.vol as volume,o.oi as open_interest,o.updated_at_cst as quoted,c.updated_at_cst as metadata,c.maturity_repaired_at_cst as repaired
        from v_cst_option_daily o join v_cst_option_contracts c on c.ts_code=o.ts_code
        where c.exchange='SHFE' and c.metal=? and o.trade_date<=? and o.trade_date<=c.maturity_date and (c.list_date is null or c.list_date<=o.trade_date)"""
        if requested and mode == "exact":
            sql += " and o.trade_date=?"
        params = [product, requested or cut[:10].replace("-", "")]
        if requested and mode == "exact":
            params.append(requested)
        if month:
            sql += " and c.underlying_symbol=?"
            params.append(month)
        if expiry:
            sql += " and c.maturity_date=?"
            params.append(ymd(expiry))
        sql += " and observed(o.updated_at_cst)<=? and observed(c.updated_at_cst)<=? and (c.maturity_repaired_at_cst is null or observed(c.maturity_repaired_at_cst)<=?)"
        params.extend([cut] * 3)
        if not requested or mode != "exact":
            last = con.execute("select max(trade_date) from (" + sql + ")", params).fetchone()[0]
            if not last:
                raise ValueError("no visible quote day")
            sql += " and o.trade_date=?"
            params.append(last)
        rows = [
            dict(x)
            for x in con.execute(sql + " order by c.maturity_date,c.exercise_price,c.call_put", params)
        ]
    else:
        # Only an explicitly versioned offline table is admissible, never a latest-day view.
        if not con.execute(
            "select 1 from sqlite_master where type='table' and name='vw_shfe_option_chain_latest'"
        ).fetchone() or not _table_exists(con, "fixture_visibility"):
            raise ValueError("dated option history unavailable")
        stamp = con.execute("select available from fixture_visibility").fetchone()[0]
        if not stamp or stamp > cut:
            raise ValueError("fixture not visible")
        source = "fixture_visibility"
        day, _ = _latest_trade_date(con, product, requested, mode)
        rows = [
            dict(x, quoted=stamp, metadata=stamp, repaired=None)
            for x in _query_options(con, product, day, expiry)
            if not month or x["underlying_symbol"] == month
        ]
    if not rows:
        raise ValueError(f"No exact trade_date match found for {product} trade_date={requested}")
    day = rows[0]["trade_date"]
    if len({x["ts_code"] for x in rows}) != len(rows):
        raise ValueError("ambiguous option quote")
    if full and _table_exists(con, "v_cst_akshare_option_snapshot"):
        quotes = {}
        # An ingestion time is never an exchange quote timestamp.
        field = (
            "quote_time_cst" if "quote_time_cst" in _columns(con, "v_cst_akshare_option_snapshot") else "NULL"
        )
        for q in con.execute(
            f"select contract_month,call_put,strike,bid,ask,updated_at_cst,{field} from v_cst_akshare_option_snapshot where metal=? and trade_date=? and observed(updated_at_cst)<=?",
            (product, day, cut),
        ):
            k = (q[0], q[1], q[2])
            quotes[k] = q if k not in quotes else None
        for x in rows:
            q = quotes.get((x["underlying_symbol"][-4:], x["call_put"], x["strike"]))
            if q:
                event = _stamp(q[6])
                ingested = _stamp(q[5])
                if event and ingested and event <= ingested and event[:10].replace("-", "") == day:
                    x.update(bid=q[3], ask=q[4], book_at=event, book_observed=ingested)
    return day, rows, source, full


def _future_rows(db, und, day, cut, full):
    from tradingagents.local_research.store import _stamp

    name = "v_cst_futures_daily" if full else "futures_daily"
    extra = ",updated_at_cst" if full else ""
    query = "select close,settle" + extra + " from " + name + " where trade_date=? and ts_code=?"
    rows = db.execute(query, (day, und + ".SHF")).fetchall()
    if len(rows) != 1 or (full and (not _stamp(rows[0][2]) or _stamp(rows[0][2]) > cut)):
        raise ValueError("exact visible same-day underlying contract required: " + und)
    return rows[0]


def load_option_chain_snapshot(
    symbol: str,
    trade_date: str | None = None,
    expiry: str | None = None,
    date_mode: str | None = None,
    *,
    as_of=None,
) -> OptionChainSnapshot:
    import re
    from datetime import datetime

    from tradingagents.local_research import active_request
    from tradingagents.local_research.request import CST, admitted_symbol, clock

    scope = active_request()
    product = normalize_product(symbol)
    if scope:
        if "options" not in scope["modules"] or product != scope["product"] or not admitted_symbol(symbol):
            raise ValueError("option chain outside requested asset")
        if trade_date and ymd(trade_date) > scope["trade_date"]:
            raise ValueError("option request exceeds research date")
        trade_date = trade_date or scope["trade_date"]
    requested = ymd(trade_date) if trade_date else None
    mode = date_mode or ("exact" if requested else "latest")
    if mode not in ("latest", "exact", "asof"):
        raise ValueError("invalid date_mode")
    if as_of is not None:
        cut = clock(as_of).isoformat()
    elif scope:
        cut = scope["as_of"]
    elif requested:
        cut = clock(requested).isoformat()
    else:
        cut = datetime.now(CST).isoformat(timespec="seconds")
    if scope:
        cut = min(cut, scope["as_of"])
    if requested and requested > cut[:10].replace("-", ""):
        raise ValueError("business day exceeds cutoff")
    match = re.search(r"(\d{4})(?:\.SHF)?$", symbol.upper())
    month = product + match[1] if match else (scope.get("contract") or "").split(".")[0] if scope else None
    with closing(connect_shfe_ro()) as con:
        con.execute("BEGIN")
        day, rows, source, full = _dated(con, product, requested, mode, expiry, month, cut)
        if sessions(con, after(day, -1), day, cut) != [day]:
            raise ValueError("option date is not a SHFE session")
        maturities = {}
        forwards = {}
        opts = []
        known = []
        if full:
            stamp = con.execute(
                "select max(updated_at_cst) from v_cst_trade_calendar where exchange='SHFE' and cal_date between ? and ?",
                (day, max(r["maturity_date"] for r in rows)),
            ).fetchone()[0]
            if stamp:
                known.append(stamp)
        terms = {}
        for r in rows:
            und = r["underlying_symbol"]
            exp = r["maturity_date"]
            if not re.fullmatch(product + r"\d{2}(0[1-9]|1[0-2])", und or "") or not r[
                "ts_code"
            ].upper().startswith(und + r["call_put"]):
                raise ValueError("ambiguous delivery identity")
            if maturities.setdefault(exp, und) != und:
                raise ValueError("ambiguous expiry delivery")
            if exp not in terms:
                terms[exp] = len(sessions(con, day, exp, cut))
            if und not in forwards:
                forwards[und] = _future_rows(con, und, day, cut, full)
            f = forwards[und]
            close, settle = f[:2]
            known.extend(
                v
                for v in [
                    r["quoted"],
                    r["metadata"],
                    r["repaired"],
                    r.get("book_observed"),
                    f[2] if full else None,
                ]
                if v
            )
            opts.append(
                OptionQuote(
                    trade_date=format_iso(day),
                    ts_code=r["ts_code"],
                    product=product,
                    call_put=r["call_put"],
                    strike=float(r["strike"]),
                    maturity_date=format_iso(exp),
                    underlying_symbol=und,
                    close=r["close"],
                    settle=r["settle"],
                    volume=float(r["volume"] or 0),
                    open_interest=float(r["open_interest"] or 0),
                    source=source,
                    bid=r.get("bid"),
                    ask=r.get("ask"),
                    futures_close=close,
                    futures_settle=settle,
                    term_sessions=terms[exp],
                    book_at=r.get("book_at"),
                )
            )
        front = maturities[min(maturities)]
        f = forwards[front]
        basis = "close" if f[0] and f[0] > 0 else "settle_fallback"
        price = f[0] if basis == "close" else f[1]
        if not price or price <= 0:
            raise ValueError("invalid futures mark")
        return OptionChainSnapshot(
            product=product,
            trade_date=format_iso(day),
            underlying_symbol=front + ".SHF",
            underlying_price=price,
            options=opts,
            source=source,
            requested_trade_date=format_iso(requested),
            trade_date_mode=mode,
            trade_date_fallback_used=bool(requested and requested != day),
            underlying_price_trade_date=format_iso(day),
            underlying_price_basis=basis,
            as_of=cut,
            known_at=max(known),
            forwards={k: dict(close=v[0], settle=v[1]) for k, v in forwards.items()},
        )
