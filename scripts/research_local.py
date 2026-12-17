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
    p.add_argument("--account", type=Path, help="Local credit account JSON (explicit opt-in)")
    p.add_argument("--task", help="Distinguish parallel studies of the same question")
    p.add_argument("--state-dir", type=Path, help="Private local checkpoint directory outside the repository")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--note", help="Private task note, not exported")
    p.add_argument("--alpha-purpose", choices=("inspection", "point_in_time"), default="inspection")
    p.add_argument("--decision-time", default="15:00:00")
    p.add_argument("--compare-etf", help="same-period ETF overlap")
    p.add_argument("--iopv-json", type=Path, help="local timestamped quote and indicative NAV")
    p.add_argument("--full-text", action="store_true", help="include local public filing text layers")
    a = p.parse_args()
    if a.full_text and a.format == "ta-brief":
        p.error("PDF text is only available in local JSON mode")
    if (a.note is not None or a.resume) and not a.state_dir:
        p.error("--state-dir required")
    if (a.account or a.state_dir) and (a.alpha_snapshot or a.format == "ta-brief"):
        p.error("private mode prohibits exports")
    if a.state_dir and a.state_dir.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        p.error("choose a private state directory outside repository")
    try:
        packet = research(
            a.question,
            a.as_of,
            symbol=a.symbol,
            trade_date=a.trade_date,
            intent=a.intent,
            account=a.account,
            task=a.task,
            compare_etf=a.compare_etf,
            full_text=a.full_text,
            iopv=json.loads(a.iopv_json.read_text(encoding="utf8")) if a.iopv_json else None,
        )
        if a.with_skills:
            from tradingagents.local_research.skill_bridge import enrich

            packet = enrich(packet)
        if a.state_dir and packet["status"] != "NEEDS_INPUT":
            from tradingagents.local_research.identity import persist

            packet = persist(packet, a.state_dir, resume=a.resume, note=a.note)
        if a.alpha_snapshot:
            packet["snapshot"] = export_panel(
                packet, a.alpha_snapshot, a.window, purpose=a.alpha_purpose, decision_time=a.decision_time
            )
        if a.format == "ta-brief":
            print(render_brief(packet))
        else:
            print(json.dumps(packet, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, OSError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
