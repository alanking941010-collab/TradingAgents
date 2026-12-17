"""Local forecast records. Only bounded, independently rescored facts may cross tasks."""

import datetime as dt
import json
import math
import re
from pathlib import Path

from .identity import digest, encoded, identify
from .request import CST, STOCK, clock, day


def folder(root):
    path = Path(root).expanduser().resolve()
    if path.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("external feedback directory required")
    return path


def stamp():
    return dt.datetime.now(CST).isoformat(timespec="seconds")


def write(root, payload):
    raw = encoded(payload)
    key = digest(raw)
    dest = folder(root) / payload["kind"]
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    if dest.is_symlink() or dest.resolve().parent != folder(root):
        raise ValueError("unsafe directory")
    p = dest / (key + ".json")
    with p.open("xb") as fh:
        fh.write(raw)
    return key


def read(root, kind, key):
    if not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("invalid reference")
    path = folder(root) / kind / (key + ".json")
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("unexpected link")
    raw = path.read_bytes()
    obj = json.loads(raw)
    if digest(raw) != key or obj["kind"] != kind:
        raise ValueError("record changed")
    return obj


def validate(packet):
    if (
        any(k in packet for k in ["snapshot_digest", "local_state", "relation"])
        or packet.get("modules") not in (["equity"], ["etf"])
        or not STOCK.fullmatch(packet.get("symbol", ""))
    ):
        raise ValueError("public single-security research only")
    if (
        packet["task_id"] != identify(packet)
        or packet["status"] not in ("OK", "LIMITED")
        or not packet["sources"]
    ):
        raise ValueError("task or source missing")
    if packet["vintage"]["source_versions_sha256"] != digest(encoded([packet["sources"], packet["data"]])):
        raise ValueError("evidence changed")
    if any(clock(s["known_at"]) > clock(packet["as_of"]) for s in packet["sources"]):
        raise ValueError("late input")
    if packet["trade_date"] > clock(packet["as_of"]).strftime("%Y%m%d"):
        raise ValueError("future market date")
    if clock(packet["as_of"]) > clock(stamp()):
        raise ValueError("future cutoff")


def register(root, packet, target, forecast_pct, thesis, falsifier):
    validate(packet)
    now = stamp()
    target = day(target)
    if (
        not isinstance(thesis, str)
        or not isinstance(falsifier, str)
        or not math.isfinite(forecast_pct)
        or not (thesis.strip() and falsifier.strip())
    ):
        raise ValueError("explicit finite forecast and falsifier required")
    if target <= now[:10].replace("-", "") or target <= packet["trade_date"]:
        raise ValueError("forecast must precede target")
    return write(
        root,
        dict(
            kind="forecast",
            created=now,
            target=target,
            task=packet["task_id"],
            thesis=thesis,
            falsifier=falsifier,
            forecast_pct=forecast_pct,
            packet=packet,
        ),
    )


def score(root, key, cutoff):
    from contextlib import closing

    from .store import _connect, _ts

    event = read(root, "forecast", key)
    p = event["packet"]
    validate(p)
    t = event["target"]
    at = clock(cutoff)
    if (
        at > clock(stamp())
        or at < clock(t[:4] + "-" + t[4:6] + "-" + t[6:] + "T15:00:00+08:00")
        or event["created"][:10].replace("-", "") >= t
    ):
        raise ValueError("outcome not yet eligible")
    name = "daily" if p["modules"] == ["equity"] else "fund_daily"
    with closing(_connect("TUSHARE")) as db:
        rows = _ts(db, dict(p, as_of=at.isoformat(), trade_date=t), name, "open,close", p["symbol"], 2)
    if not rows or rows[0]["trade_date"] != t or len(rows) > 1 and rows[1]["trade_date"] == t:
        raise ValueError("exact unique outcome required")
    r = rows[0]
    o, c = r["open"], r["close"]
    if clock(r["known_at"]).strftime("%Y%m%d%H%M%S") < t + "150000":
        raise ValueError("premature outcome")
    if r["trade_date"] != t or not all(x and math.isfinite(x) and x > 0 for x in (o, c)):
        raise ValueError("invalid quote")
    if event["task"] != p["task_id"] or event["created"] < p["as_of"] or event["created"] > at.isoformat():
        raise ValueError("forecast chronology")
    actual = 100 * (c / o - 1)
    error = abs(actual - event["forecast_pct"])
    return dict(
        symbol=p["symbol"],
        target=t,
        metric="open_to_close_pct",
        source=r["source"],
        known_at=r["known_at"],
        actual=actual,
        absolute_error=error,
        beats_zero=error < abs(actual),
        direction_correct=event["forecast_pct"] * actual > 0,
    )


def settle(root, key, cutoff):
    outcome = score(root, key, cutoff)
    return write(
        root,
        dict(
            kind="review", forecast=key, reviewed=stamp(), cutoff=clock(cutoff).isoformat(), outcome=outcome
        ),
    )


def recall(root, packet):
    validate(packet)
    cut = packet["as_of"]
    out = []
    seen = set()
    for path in sorted((folder(root) / "review").glob("*.json")):
        event = read(root, "review", path.stem)
        key = event["forecast"]
        if event["reviewed"] > cut or event["cutoff"] > cut or key in seen:
            continue
        proposal = read(root, "forecast", key)
        if (
            proposal["task"] == packet["task_id"]
            or proposal["packet"]["symbol"] != packet["symbol"]
            or proposal["target"] > packet["trade_date"]
        ):
            continue
        fact = score(root, key, event["cutoff"])
        if event["reviewed"] < event["cutoff"] or fact != event["outcome"] or fact["known_at"] > cut:
            raise ValueError("outcome cannot be reproduced")
        out.append(
            dict(
                reference=path.stem,
                reviewed_at=event["reviewed"],
                forecast_pct=proposal["forecast_pct"],
                **fact,
            )
        )
        seen.add(key)
    return out
