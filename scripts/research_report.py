"""Explicit local report generation. No scheduler registration or order execution."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research.reporting import generate


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--item",
        action="append",
        required=True,
        help="equity:CODE, etf:CODE, commodity:CU/AU/AUyymm/AG/AGyymm/ALyymm, review:CUyymm/AUyymm/AGyymm/ALyymm, iv:MONTH or portfolio alone",
    )
    p.add_argument("--trade-date", required=True)
    p.add_argument("--as-of", required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--account", type=Path)
    p.add_argument("--iv-archive", type=Path)
    p.add_argument(
        "--ov-script",
        type=Path,
        help="Explicitly archive the public Markdown projection via local ov_notes.py",
    )
    p.add_argument(
        "--review-root",
        type=Path,
        help="Public review archive (review:CUyymm, review:AUyymm review:AGyymm or review:ALyymm)",
    )
    p.add_argument("--review-ref", help="Exact decision SHA-256")
    p.add_argument("--review-task")
    p.add_argument("--review-question")
    a = p.parse_args()
    print(
        generate(
            a.item,
            a.trade_date,
            a.as_of,
            a.out,
            account=a.account,
            iv_archive=a.iv_archive,
            ov_script=a.ov_script,
            review_root=a.review_root,
            review_ref=a.review_ref,
            review_task=a.review_task,
            review_question=a.review_question,
        )
    )


if __name__ == "__main__":
    main()
