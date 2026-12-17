"""Run an offline, integer-lot SHFE replay. No broker or model connection."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dataclasses import replace

from tradingagents.options.data_loader import normalize_product
from tradingagents.options.hedge import Costs, default_costs
from tradingagents.options.replay import build_option_strategy_replay


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("symbol", "strategy", "entry", "exit"):
        p.add_argument(name)
    p.add_argument("--lots", type=int, default=1)
    p.add_argument("--expiry")
    p.add_argument("--basis", choices=["auto", "close", "settle", "mid"], default="auto")
    p.add_argument("--costs-json", type=Path)
    p.add_argument("--cost-scale", type=float, default=1)
    p.add_argument("--as-of", help="Explicit retrospective run only; default per-session 15:00 CST")
    p.add_argument("--decision-time", default="15:00:00")
    a = p.parse_args()
    try:
        fees = (
            Costs(**json.loads(a.costs_json.read_text(encoding="utf-8")))
            if a.costs_json
            else default_costs(normalize_product(a.symbol))
        )
        data = build_option_strategy_replay(
            a.symbol,
            a.strategy,
            a.entry,
            review_dates=[a.entry, a.exit] if a.entry != a.exit else [a.entry],
            expiry=a.expiry,
            as_of=a.as_of,
            decision_time=a.decision_time,
            lots=a.lots,
            policy=a.basis,
            costs=replace(fees, scale=fees.scale * a.cost_scale),
        )
        print(json.dumps(data, allow_nan=False, ensure_ascii=False, indent=2))
    except (TypeError, ValueError, OSError) as ex:
        p.error(str(ex))


if __name__ == "__main__":
    main()
