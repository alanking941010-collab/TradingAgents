"""Opt-in, bounded matched-run benchmark. No custom text or private input."""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research import research_benchmark as bench


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--live", action="store_true")
    p.add_argument("--pin")
    p.add_argument("--jobs", type=int, choices=(1, 2, 3, 4), default=2)
    args = p.parse_args()
    root = bench.feedback.folder(args.out)
    if not args.live:
        bench.preview(root)
        return
    if not args.pin:
        p.error("--pin is required after local preview")
    keys = [s + "_" + d for d in bench.DATES for s in bench.PRODUCTS]
    if (root / "cells").exists():
        raise ValueError("immutable run; use another archive")
    inputs = {key: bench.live_input(root, key, args.pin) for key in keys}

    def run(task):
        key, i = task
        for arm in "ABC" if not i else "CBA":
            bench.run_arm(root, key, i, arm, *inputs[key])

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(run, [(key, i) for i in range(bench.REPS) for key in keys]))
    print("FINISHED; inspect failed cells separately")


if __name__ == "__main__":
    main()
