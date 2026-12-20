"""Pinned fourth arm: reproduce the historical public packets; no user-defined prompts."""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.finance_policy import read_policy
from tradingagents.local_research import locked_review as engine
from tradingagents.local_research import research_benchmark as old
from tradingagents.local_research.identity import digest, encoded

BASELINE = "5351f6a856cb794cf80822d7ea9d7a74d883c1840212f9a048cd362f1a2739dc"


def inputs(baseline):
    raw = (baseline / "protocol.json").read_bytes()
    if digest(raw) != BASELINE:
        raise ValueError("original protocol required")
    frozen = json.loads(raw)
    if (
        encoded(old.PROTOCOL) != encoded(frozen["protocol"])
        or read_policy()[0][0][1] != old.PROTOCOL["model"]
    ):
        raise ValueError("model or questionnaire differs")
    cases = {}
    for key, pin in frozen["cases"].items():
        q, kw = old.case(*key.split("_"))
        request = old.evidence.public_request(q, old.CUT, **kw)
        packet = old.evidence.prepare(q, old.CUT, **kw)
        old.checked(packet)
        engine.bind(request, packet)
        current = dict(question=q, packet=packet)
        if (
            packet["packet_id"] != pin
            or encoded(current) != (baseline / "inputs" / (key + ".json")).read_bytes()
        ):
            raise ValueError("not paired: " + key)
        cases[key] = current
    return cases


def protocol(cases):
    return dict(
        arm="D",
        validation_version="wording.2",
        baseline=BASELINE,
        model=old.PROTOCOL["model"],
        question=old.PROMPT,
        scoring=old.PROTOCOL["scoring"],
        reps=old.REPS,
        packets={k: v["packet"]["packet_id"] for k, v in cases.items()},
        facts={k: old.evidence.checksum(engine.lock(v["packet"])) for k, v in cases.items()},
        code={
            Path(path).name: digest(Path(path).read_bytes())
            for path in [__file__, old.__file__, engine.__file__]
        },
        treatment="Same question; program computes and cites. One primary-model hypothesis, no paid retry. Model chooses focus, horizon and sign change. Program renders tests. Score system facts plus separate strict completed answers. No forecast score.",
    )


def run_case(root, key, rep, item):
    dest = root / "cells" / key / str(rep)
    dest.mkdir(parents=True, exist_ok=False)
    result = engine.review(item["packet"], dest)
    rec = engine.verify(dest, result["reference"], item["packet"])
    if rec.get("validation_version", "wording.2") != "wording.2":
        raise ValueError("legacy benchmark version drift")
    facts = {k: dict(sign=v["sign"], refs=v["refs"]) for k, v in rec["locked"]["facts"].items()}
    op = rec["opinion"]
    ans = None
    if op:
        ans = old.Answer.model_validate(facts | {k: v for k, v in op.items() if k != "links"}).model_dump()
    row = dict(
        case=key,
        repeat=rep,
        question=item["question"],
        arm="D",
        validation_version="wording.2",
        packet_id=item["packet"]["packet_id"],
        answer=ans,
        program=facts,
        elapsed_s=rec["elapsed_s"],
        **result,
    )
    old.dump(dest / "result.json", row)
    print(
        key,
        rep,
        rec["status"],
        rec["error"],
        [v["usage"].get("total_tokens") for v in rec["attempts"]],
        flush=True,
    )
    return ans is not None


def launch(root, cases, plan, pin, jobs):
    for k, item in cases.items():
        if (root / "preview" / (k + ".json")).read_bytes() != encoded(engine.lock(item["packet"])):
            raise ValueError("changed preview")
    if not pin or digest(encoded(plan)) != pin or (root / "protocol.json").read_bytes() != encoded(plan):
        raise ValueError("preview mismatch")
    (root / "cells").mkdir(exist_ok=False)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        work = [pool.submit(run_case, root, k, rep, x) for rep in range(old.REPS) for k, x in cases.items()]
        completed = [task.result() for task in work]
    print("explanations", sum(completed), "of", len(completed))
    return 0 if all(completed) else 2


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--live", action="store_true")
    p.add_argument("--pin")
    p.add_argument("--jobs", type=int, choices=range(1, 5), default=2)
    args = p.parse_args()
    root = old.feedback.folder(args.out)
    baseline = old.feedback.folder(args.baseline)
    if root.is_relative_to(baseline) or baseline.is_relative_to(root):
        p.error("use independent directories")
    if args.live and (not args.pin or (root / "cells").exists()):
        p.error("requires pin and unspent preview")
    cases = inputs(baseline)
    plan = protocol(cases)
    if args.live:
        return launch(root, cases, plan, args.pin, args.jobs)
    root.mkdir(exist_ok=False, parents=True)
    for key, item in cases.items():
        locked = engine.lock(item["packet"])
        old.dump(root / "preview" / (key + ".json"), locked)
        print(key, locked["packet_id"], locked["alerts"])
    old.dump(root / "protocol.json", plan)
    print("pin", digest(encoded(plan)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
