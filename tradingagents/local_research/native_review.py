"""Explicit native reader for public WSL reviews of Windows-hosted SQLite stores."""

import json
import os
import re
import subprocess
from pathlib import Path

from .identity import digest, encoded


def native_scope(req):
    if req.get("relation"):
        return False
    return req["modules"] == ["commodity", "options"] or (
        req["modules"] == ["commodity"]
        and req.get("product") in ("AU", "AG", "AL")
        and bool(re.fullmatch(req["product"] + r"(?:\d{4}\.SHF)?", req.get("symbol", "")))
    )


def native_prepare(req, question, as_of, args, *, extras):
    exe = os.environ.get("TRADINGAGENTS_NATIVE_REVIEW_PYTHON")
    if not exe or os.name == "nt" or not native_scope(req):
        return None
    if any(x is not None for x in extras) or any(
        os.environ.get("TRADINGAGENTS_" + name + "_DB") for name in ("TUSHARE", "METALS", "SHFE_OPTIONS")
    ):
        raise ValueError("native public review does not accept overrides")
    base = Path(__file__).resolve().parents[2]
    if (
        not re.fullmatch(r"/mnt/[a-z]/.+", str(base))
        or not Path(exe).is_absolute()
        or not Path(exe).is_file()
    ):
        raise ValueError("native reader unavailable")
    script = base.parts[2].upper() + ":/" + "/".join(base.parts[3:] + ("scripts", "native_public_review.py"))
    request = encoded(dict(question=question, as_of=as_of, **args))
    result = subprocess.run(
        [exe, "-I", "-B", "-X", "utf8", script], input=request, capture_output=True, timeout=100
    )
    if result.returncode or len(result.stdout) > 2000000:
        raise ValueError("native public reader failed")
    packet = json.loads(result.stdout)
    if "error" in packet:
        raise ValueError(packet["error"])
    scope = packet["scope"]
    if (
        packet.get("schema") != "review.v1"
        or packet["task_id"] != req["task_id"]
        or scope["day"] != req["trade_date"]
        or scope["as_of"] != req["as_of"]
        or scope["symbols"] != [req["symbol"]]
        or scope["modules"] != req["modules"]
        or digest(encoded({k: v for k, v in packet.items() if k != "packet_id"})) != packet["packet_id"]
        or any(
            c["known_at"] > req["as_of"] or k != "E" + digest(encoded([scope, c]))[:10]
            for k, c in packet["cards"].items()
        )
    ):
        raise ValueError("native packet mismatch")
    return packet
