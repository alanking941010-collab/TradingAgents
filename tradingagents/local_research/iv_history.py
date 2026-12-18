"""Append-only SHFE research vintages. Source stores are always query-only."""

import collections
import contextlib
import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
import zlib
from pathlib import Path

from .iv_verification import RATE, UNIVERSE, positive, price, solve, term
from .request import CST, clock, day
from .store import _connect, _stamp

VERSION = "paired-close-settle-1"


def now():
    return dt.datetime.now(CST).isoformat(timespec="microseconds")


def raw(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def sha(b):
    return hashlib.sha256(b).hexdigest()


def read_sources(folder):
    extra = {}
    opts = {}
    cal = {}
    provenance = {}
    for file in sorted(Path(folder).glob("*.json")):
        blob = file.read_bytes()
        doc = json.loads(blob)
        key = doc["endpoint"]
        at = doc["received"]
        if not _stamp(at) or at > now():
            raise ValueError("invalid source timestamp")
        provenance[file.name] = sha(blob)
        for x in doc["rows"]:
            if key == "trade_cal":
                if x["exchange"] != "SHFE" or x["cal_date"] != "20221231":
                    continue
                if int(x["is_open"]) != 0 or x["pretrade_date"] != "20221230":
                    raise ValueError("calendar disagreement")
                cal[x["cal_date"]] = (int(x["is_open"]), at)
            elif key in ("fut_daily", "opt_daily"):
                dest = extra if key == "fut_daily" else opts
                k = (x["trade_date"], x["ts_code"])
                v = dict(x, observed=at, receipt=sha(blob))
                if k in dest and dest[k] != v:
                    raise ValueError("source duplicate")
                dest[k] = v
            else:
                raise ValueError("unexpected source")
    return extra, opts, cal, provenance


def put_version(db, data, at):
    ds = data["day"]
    sym = data["symbol"]
    body = raw(data)
    digest = sha(body)
    prior = db.execute(
        "select observed,digest from versions where day=? and symbol=? order by observed desc limit 1",
        (ds, sym),
    ).fetchone()
    if prior:
        if at <= prior[0]:
            raise ValueError("clock regression")
        if digest == prior[1]:
            return False
    if not _stamp(at) or at[:10].replace("-", "") < ds or at > now():
        raise ValueError("capture timestamp")
    db.execute("insert into versions values(?,?,?,?,?)", (ds, sym, at, digest, zlib.compress(body, 4)))
    return True


def open_store(path):
    path = Path(path).resolve()
    path.parent.mkdir(exist_ok=True, parents=True)
    if path.is_relative_to(Path(__file__).resolve().parents[2]) or path.suffix != ".sqlite3":
        raise ValueError("use a dedicated external .sqlite3 store")
    db = sqlite3.connect(path, timeout=8)
    if (
        db.execute("pragma application_id").fetchone()[0] != 0x49564831
        and db.execute("select 1 from sqlite_master limit 1").fetchone()
    ):
        db.close()
        raise ValueError("not an IV archive")
    db.executescript("""pragma application_id=0x49564831; pragma synchronous=FULL;
    create table if not exists versions(day text,symbol text,observed text,digest text,payload blob,primary key(day,symbol,observed)) without rowid;
    create table if not exists batches(finished text primary key,metadata text not null);
    """)
    db.executescript("""
    CREATE TRIGGER IF NOT EXISTS prevent_version_replace BEFORE INSERT ON versions
    WHEN EXISTS(SELECT 1 FROM versions WHERE day=NEW.day AND symbol=NEW.symbol AND observed>=NEW.observed)
    BEGIN SELECT RAISE(ABORT,'non-monotonic vintage'); END;
    CREATE TRIGGER IF NOT EXISTS prevent_batch_replace BEFORE INSERT ON batches
    WHEN EXISTS(SELECT 1 FROM batches WHERE finished=NEW.finished)
    BEGIN SELECT RAISE(ABORT,'existing receipt'); END;
    """)
    for table in ["versions", "batches"]:
        for op in ["update", "delete"]:
            db.execute(
                f"create trigger if not exists protect_{table}_{op} before {op} on {table} begin select raise(abort,'append only');end"
            )
    return db


def lookup(path, symbol, date, cutoff, strict=False):
    date = day(date)
    symbol = symbol.upper().removesuffix(".SHF")
    # Retain the exact instant: request.clock() normally truncates fractional seconds.
    cut = clock(cutoff)
    if isinstance(cutoff, str) and "T" in cutoff:
        precise = dt.datetime.fromisoformat(cutoff)
        if precise.tzinfo is None:
            raise ValueError("explicit time zone required")
        cut = precise.astimezone(CST)
    limit = cut.isoformat(timespec="microseconds")
    if strict and cut.strftime("%Y%m%d") > date:
        limit = (
            dt.datetime.strptime(date, "%Y%m%d")
            .replace(tzinfo=CST, hour=23, minute=59, second=59, microsecond=999999)
            .isoformat(timespec="microseconds")
        )
    if cut > dt.datetime.now(CST):
        raise ValueError("future cutoff")
    with contextlib.closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("pragma query_only=on")
        row = db.execute(
            "select observed,digest,payload from versions where day=? and symbol=? and observed<=? order by observed desc limit 1",
            (date, symbol, limit),
        ).fetchone()
    if row is None:
        return None
    stamp, digest, blob = row
    body = zlib.decompress(blob)
    data = json.loads(body)
    if sha(body) != digest or (data["day"], data["symbol"]) != (date, symbol) or data["method"] != VERSION:
        raise ValueError("bad version")
    return dict(known_at=stamp, digest=digest, data=data)


def value(data, basis):
    if basis not in ("close", "settle"):
        raise ValueError("choose close or settle")
    future = data["future"]
    other = data["reference"]
    n = data["sessions"]
    sym = data["symbol"]
    ds = data["day"]
    errors = []
    rows = []
    result = dict(basis=basis, valid=False, errors=errors, iv=None, legs=rows, volume=0)
    if data["blocked"]:
        errors.extend(data["blocked"])
        return result
    if not future or not other:
        errors.append("NO_MATCHED_FUTURE")
        return result
    f = future[basis]
    result["forward"] = f
    if not positive(f) or not positive(other[basis]) or abs(f - other[basis]) > 1e-8:
        errors.append("MISMATCHED_" + basis.upper())
        return result
    if not n or n <= 0:
        errors.append("TERM")
        return result
    for x in data["quotes"]:
        k = x["strike"]
        code = x["code"]
        px = x[basis]
        vol = x["vol"]
        if not positive(vol):
            continue
        if not positive(k):
            errors.append("STRIKE")
            continue
        if abs(k - f) / f > 0.03:
            continue
        cp = 1 if x["side"] == "C" else -1
        leaf = dict(code=code, vol=vol, strike=k, price=px, iv=None)
        rows.append(leaf)
        result["volume"] += vol
        if (
            not re.fullmatch(re.escape(sym) + x["side"] + r"\d+(?:\.\d+)?\.SHF", code)
            or x["side"] not in ("P", "C")
            or float(code[len(sym) + 1 : -4]) != k
            or x["expiry"] != data["expiry"]
        ):
            errors.append("CONTRACT")
            continue
        intrinsic = max(cp * (f - k), 0) * math.exp(-RATE * n / 252)
        if not positive(px):
            errors.append("MISSING_PRICE")
            continue
        if px <= intrinsic + 1e-9:
            errors.append("AT_OR_BELOW_INTRINSIC")
            continue
        sigma = solve(f, k, n / 252, cp, px)
        if not positive(sigma) or abs(price(f, k, n / 252, sigma, cp) - px) > 1.1e-7:
            errors.append("NON_INVERTIBLE")
            continue
        leaf["iv"] = sigma
    if len(rows) < 2:
        errors.append("THIN")
    if len({x["code"] for x in rows}) != len(rows):
        errors.append("DUPLICATE")
    result["errors"] = list(dict.fromkeys(errors))
    if not errors:
        result.update(valid=True, iv=math.fsum(x["iv"] * x["vol"] for x in rows) / result["volume"])
    return result


def packets(c, t, first, last, sources):
    extra, opts, patches, provenance = sources
    marks = ",".join("?" for _ in UNIVERSE)
    cal = {
        d: (i, at)
        for d, i, at in c.execute(
            "select cal_date,is_open,updated_at_cst from v_cst_trade_calendar where exchange='SHFE'"
        )
    }
    for d, v in patches.items():
        if d in cal and v[0] != cal[d][0]:
            raise ValueError("inconsistent calendar")
        cal.setdefault(d, v)
    dates = [
        x[0]
        for x in c.execute(
            "select distinct trade_date from option_daily where trade_date between ? and ? order by 1",
            (first, last),
        )
    ]
    for i in range(0, len(dates), 24):
        lo, hi = dates[i], dates[min(i + 23, len(dates) - 1)]
        futures = {
            (x["trade_date"], x["ts_code"]): dict(x)
            for x in c.execute(
                "select trade_date,ts_code,close,settle,vol,oi,high,low,pre_settle,updated_at_cst from v_cst_futures_daily where trade_date between ? and ?",
                (lo, hi),
            )
        }
        summaries = {
            (x["trade_date"], x["underlying_symbol"]): dict(x)
            for x in c.execute(
                "select trade_date,underlying_symbol,term_validity,term_trading_days,maturity_date,atm_iv,atm_volume,atm_legs,forward,calc_at_cst from v_cst_iv_rv_spread where trade_date between ? and ?",
                (lo, hi),
            )
        }
        quotes = collections.defaultdict(list)
        for row in c.execute(
            f"""select o.trade_date day,m.underlying_symbol symbol,o.ts_code code,m.call_put side,m.exercise_price strike,m.maturity_date expiry,o.vol,o.close,o.settle,o.price_basis,o.iv,o.updated_at_cst quoted_at,m.updated_at_cst metadata_at,m.maturity_repaired_at_cst repair_at,o.iv_calc_at_cst iv_at from v_cst_option_daily o join v_cst_option_contracts m using(ts_code) where o.trade_date between ? and ? and m.exchange='SHFE' and m.metal in ({marks}) and o.vol>0 order by o.trade_date,m.underlying_symbol,o.ts_code""",
            (lo, hi, *UNIVERSE),
        ):
            x = dict(row)
            key = x.pop("day"), x.pop("symbol")
            quotes[key].append(x)
        groupkeys = set(quotes) | set(summaries)
        ref = {}
        for symbol in sorted({k[1] for k in groupkeys}):
            for row in t.execute(
                "select trade_date,ts_code,close,settle,vol,oi,_ingested_at_cst observed from v_cst_raw_fut_daily where ts_code=? and trade_date between ? and ?",
                (symbol + ".SHF", lo, hi),
            ):
                k = (row["trade_date"], row["ts_code"])
                if k in ref:
                    raise ValueError("duplicate future")
                ref[k] = dict(row)
        for ds, sym in sorted(groupkeys):
            key = ds, sym + ".SHF"
            future = futures.get(key)
            other = ref.get(key)
            source = "raw_fut_daily"
            summary = summaries.get((ds, sym))
            legs = quotes.get((ds, sym), [])
            block = []
            if not other and key in extra:
                other = extra[key]
                source = "Tushare.fut_daily.receipt"
            if not other:
                source = "missing"
            if summary and summary["term_validity"] != "ok":
                block.append("EXCLUDED:" + str(summary["term_validity"]))
            if (
                future
                and positive(future["pre_settle"])
                and positive(future["close"])
                and future["close"] in (future["high"], future["low"])
                and abs(future["close"] / future["pre_settle"] - 1) >= 0.06
            ):
                block.append("LIMIT_LOCKED")
            expiry = summary["maturity_date"] if summary else (legs[0]["expiry"] if legs else None)
            if not expiry or not re.fullmatch(r"\d{8}", expiry):
                block.append("EXPIRY")
                expiry = ds
            n, cat = term(cal, ds, expiry)
            if not n:
                block.append("CALENDAR_OR_EXPIRY")
            if summary and n and summary["term_trading_days"] != n:
                block.append("TERM_MISMATCH")
            calrows = []
            if n:
                start = dt.date.fromisoformat(ds)
                end = dt.date.fromisoformat(expiry)
                calrows = [
                    (start + dt.timedelta(days=j)).strftime("%Y%m%d") for j in range((end - start).days + 1)
                ]
            if any(
                x["expiry"] != expiry or x["code"][:6] != sym or not x["quoted_at"] or not x["metadata_at"]
                for x in legs
            ):
                block.append("INVALID_CHAIN")
            if not re.fullmatch("[A-Z]{2}[0-9]{2}(0[1-9]|1[0-2])", sym):
                block.append("CONTRACT")
            if not legs:
                block.append("NO_TRADED_OPTIONS")
            calpatch = "20221231" in calrows and cal["20221231"] == patches.get("20221231")
            obj = dict(
                method=VERSION,
                day=ds,
                symbol=sym,
                expiry=expiry,
                sessions=n,
                calendar_at=cat,
                open_dates=[k for k in calrows if cal[k][0]],
                calendar_patch=provenance.get("trade_cal_SHFE.json") if calpatch else None,
                reference_source=source,
                reference=other,
                future=future,
                original=summary,
                quotes=legs,
                blocked=block,
            )
            obj["series"] = {k: value(obj, k) for k in ("close", "settle")}
            if (ds, sym) in summaries and any((ds, x["code"]) in opts for x in legs):
                api = {
                    k[1]: v for k, v in opts.items() if k[0] == ds and k[1][:6] == sym and positive(v["vol"])
                }
                local = {x["code"]: x for x in legs}
                bad = sorted(
                    (set(api) ^ set(local))
                    | {
                        code
                        for code in api.keys() & local.keys()
                        if any(api[code][field] != local[code][field] for field in ("vol", "close", "settle"))
                    }
                )
                obj["chain_check"] = dict(
                    mismatches=bad,
                    remote_count=len(api),
                    local_count=len(local),
                    receipt=provenance["opt_daily_" + ds + ".json"],
                )
                if bad:
                    obj["blocked"].append("UPSTREAM_CONFLICT")
                    obj["series"] = {k: value(obj, k) for k in ("close", "settle")}
            yield obj


def capture(path, folder, start, end):
    start = day(start)
    end = day(end)
    if not Path(folder).is_dir():
        raise ValueError("source receipt directory unavailable")
    sources = read_sources(folder)
    meta = dict(start=start, end=end, started=now(), new=0, checked=0, latest=None)
    if start > end or end > meta["started"][:10].replace("-", ""):
        raise ValueError("bad date range")
    with (
        contextlib.closing(open_store(path)) as db,
        contextlib.closing(_connect("SHFE_OPTIONS")) as c,
        contextlib.closing(_connect("TUSHARE")) as t,
    ):
        db.execute("BEGIN IMMEDIATE")
        for x in packets(c, t, start, end, sources):
            # Never expose an input before the time its source records as observed.
            stamps = [item.get("observed") for item in (x.get("reference"),) if item]
            stamps += [item.get("updated_at_cst") for item in (x.get("future"),) if item]
            stamps += [x["original"]["calc_at_cst"]] if x.get("original") else []
            stamps += [x["calendar_at"]] if x.get("calendar_at") else []
            stamps += [
                leg[k]
                for leg in x["quotes"]
                for k in ("quoted_at", "metadata_at", "repair_at", "iv_at")
                if leg.get(k)
            ]
            wall = dt.datetime.now(CST)
            if any(
                not _stamp(tick) or dt.datetime.fromisoformat(tick).astimezone(CST) > wall for tick in stamps
            ):
                raise ValueError("missing or future source observation")
            meta["checked"] += 1
            meta["latest"] = x["day"]
            meta["new"] += put_version(db, x, now())
        if not meta["checked"]:
            raise ValueError("no input rows")
        meta["finished"] = now()
        db.execute("insert into batches values(?,?)", (meta["finished"], raw(meta).decode()))
        db.commit()
    return meta


def archived_request(req, path, basis, save, limits):
    if (
        basis not in ("close", "settle", "both")
        or not req.get("contract")
        or req.get("relation")
        or "iv_mode" not in req
    ):
        raise ValueError("IV archive requires one exact futures month and IV intent")
    v = lookup(path, req["contract"], req["trade_date"], req["as_of"], req["iv_mode"] == "strict")
    if v is None:
        limits.append("NO_VERSION_VISIBLE")
        return
    d = v["data"]
    selected = ("close", "settle") if basis == "both" else (basis,)
    for name in selected:
        result = value(d, name)
        if result != d["series"][name]:
            raise ValueError("IV archive failed recalculation")
        summary = d.get("original") or {}
        item = dict(
            source="shfe_iv_history." + name,
            known_at=_stamp(v["known_at"]),
            version=v["digest"],
            method=VERSION,
            trade_date=d["day"],
            contract=d["symbol"],
            expiry=d["expiry"],
            term_trading_days=d["sessions"],
            leg_basis=name,
            reference_source=d["reference_source"],
            calendar_repaired=bool(d["calendar_patch"]),
            original_legs=summary.get("atm_legs"),
            original_volume=summary.get("atm_volume"),
            leg_count=len(result["legs"]),
            volume=result["volume"],
            forward=result.get("forward"),
            atm_iv=result["iv"],
            verified=result["valid"],
            reason_codes=result["errors"],
            usable_for_execution=False,
        )
        if not result["valid"]:
            limits.extend(name.upper() + ":" + x for x in result["errors"])
        save("archived_iv_" + name, item)
