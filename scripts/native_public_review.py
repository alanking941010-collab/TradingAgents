"""Read one bounded, public commodity review on the Windows host, never account data."""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research import evidence
from tradingagents.local_research.identity import encoded
from tradingagents.local_research.native_review import native_scope

if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit(2)
    data = json.loads(sys.stdin.buffer.read(65536))
    req = evidence.public_request(**data)
    if not native_scope(req) or any(
        os.environ.get("TRADINGAGENTS_" + name + "_DB") for name in ("TUSHARE", "METALS", "SHFE_OPTIONS")
    ):
        raise SystemExit(2)
    try:
        packet = evidence.prepare(**data)
    except ValueError as ex:
        if not str(ex).startswith(("source unavailable:", "missing exact market anchor:")):
            raise
        packet = dict(error=str(ex))
    sys.stdout.buffer.write(encoded(packet))
