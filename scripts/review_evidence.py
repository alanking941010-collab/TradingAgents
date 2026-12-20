"""Explicit opt-in evidence review. No account, arbitrary model prompt, state or trade arguments."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research import evidence, feedback


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("question")
    p.add_argument("--as-of", required=True)
    p.add_argument("--iv-mode", choices=("auto", "strict", "review"), default="auto")
    p.add_argument("--trade-date", required=True)
    p.add_argument("--symbol")
    p.add_argument("--task")
    p.add_argument("--archive", required=True, type=Path)
    p.add_argument("--alpha-evidence", type=Path)
    p.add_argument("--archive-pin")
    p.add_argument("--experience-dir", type=Path)
    p.add_argument(
        "--live",
        action="store_true",
        help="one structured interpretation of public facts; original panel only with --panel",
    )
    p.add_argument(
        "--panel",
        action="store_true",
        help="explicitly request the original multi-role assessment with --live",
    )
    p.add_argument(
        "--probability", action="store_true", help="three-session research only; not a sealed forecast"
    )
    a = p.parse_args()
    if a.probability and (not a.live or a.panel):
        p.error("--probability requires --live without --panel")
    if a.panel and not a.live:
        p.error("--panel requires --live")
    req = evidence.public_request(
        a.question, a.as_of, symbol=a.symbol, trade_date=a.trade_date, task=a.task, iv_mode=a.iv_mode
    )
    root = feedback.folder(a.archive)
    if not a.live or not a.panel:
        from tradingagents.local_research import locked_review as locked

        if a.live and not locked.eligible(req):
            p.error(
                "single reading requires CU/AU/AG/AL dated joint evidence; manual panel requires --live --panel"
            )
        out = evidence.prepare(
            a.question,
            a.as_of,
            symbol=a.symbol,
            trade_date=a.trade_date,
            task=a.task,
            alpha=a.alpha_evidence,
            archive_pin=a.archive_pin,
            experience=a.experience_dir,
            iv_mode=a.iv_mode,
        )
        if a.live:
            locked.bind(req, out)
            from tradingagents.local_research import structured_reading

            if a.probability:
                from tradingagents.local_research import probability_review

                result = probability_review.research(out, root)
            else:
                result = structured_reading.review(out, root, version=structured_reading.ACTORS)
            print(json.dumps(result, ensure_ascii=False, allow_nan=False))
            return 0 if result["status"] == "EXPLAINED" else 2
        print(json.dumps(out, ensure_ascii=False, allow_nan=False))
        return 0
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    cfg = dict(
        DEFAULT_CONFIG,
        results_dir=str(root / "runtime" / "results"),
        data_cache_dir=str(root / "runtime" / "cache"),
        memory_log_path=str(root / "runtime" / "memory.md"),
        checkpoint_enabled=False,
    )
    graph = TradingAgentsGraph(config=cfg)
    state, signal = graph.propagate(
        a.symbol,
        a.trade_date,
        question=a.question,
        task=a.task,
        as_of=a.as_of,
        evidence_archive=root,
        alpha_evidence=a.alpha_evidence,
        archive_pin=a.archive_pin,
        experience_dir=a.experience_dir,
        iv_mode=a.iv_mode,
    )
    item = state["evidence_review"]
    assert signal is None
    print(
        json.dumps(
            {
                k: item[k]
                for k in ("reference", "status", "stage", "reason", "decision", "task_id")
                if k in item
            },
            ensure_ascii=False,
            allow_nan=False,
        )
    )
    return 0 if item["status"] == "REVIEWED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
