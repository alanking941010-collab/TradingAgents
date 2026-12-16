"""Local-only research runner, without model or network calls."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research import export_panel, render_brief, research


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("question")
    p.add_argument("--as-of", required=True)
    p.add_argument("--trade-date")
    p.add_argument("--symbol")
    p.add_argument("--intent", default="auto")
    p.add_argument("--format", choices=["json", "ta-brief"], default="json")
    p.add_argument("--alpha-snapshot", type=Path)
    p.add_argument("--window", type=int, default=60)
    p.add_argument("--with-skills", action="store_true")
    a = p.parse_args()
    try:
        packet = research(a.question, a.as_of, symbol=a.symbol, trade_date=a.trade_date, intent=a.intent)
        if a.with_skills:
            from tradingagents.local_research.skill_bridge import enrich

            packet = enrich(packet)
        if a.alpha_snapshot:
            packet["snapshot"] = export_panel(packet, a.alpha_snapshot, a.window)
        if a.format == "ta-brief":
            print(render_brief(packet))
        else:
            print(json.dumps(packet, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, OSError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
