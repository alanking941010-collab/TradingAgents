"""Bounded historical validation, alternating old/new using the same public cards."""

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.finance_policy import read_policy
from tradingagents.local_research import evidence, feedback
from tradingagents.local_research import locked_review as old
from tradingagents.local_research import research_benchmark as bench
from tradingagents.local_research import structured_reading as new
from tradingagents.local_research.identity import digest, encoded

PRE = "91274b04c9ca4107c82813970908c67a6c49c9e3ba993f989e216aa8e222d7ee"
DAYS = ("20261102", "20261110", "20261118", "20261126")
VERSIONS = ("wording.2", new.VERSION)


def contract(product, day):
    if day not in DAYS or product not in bench.PRODUCTS or day in bench.DATES:
        raise ValueError("outside holdout")
    return product + ("2612" if int(day[-2:]) <= 15 else "2701")


def order(index, rep):
    if rep not in (0, 1):
        raise ValueError("rep")
    return VERSIONS if (index + rep) % 2 == 0 else VERSIONS[::-1]


def design(spec):
    if digest(spec.read_bytes()) != PRE:
        raise ValueError("changed pre-registration")
    cfg = json.loads(spec.read_bytes())
    forbidden = set(cfg["previous_anchor_dates"]) | set(bench.DATES) | {cfg["reserved"]}
    if (
        forbidden.intersection(DAYS)
        or len(set(DAYS)) != 4
        or cfg["cutoff"] != bench.CUT
        or cfg["universe"] != list(bench.PRODUCTS)
    ):
        raise ValueError("leaked date or changed scope")
    chain, _ = read_policy()
    if chain[0] != ("deepseek", bench.PROTOCOL["model"]):
        raise ValueError("model changed")
    return dict(
        spec=PRE,
        days=list(DAYS),
        question=bench.PROMPT,
        model=chain[0][1],
        protocol=cfg,
        versions=list(VERSIONS),
        files={
            Path(f).name: digest(Path(f).read_bytes())
            for f in [__file__, old.__file__, new.__file__, bench.__file__, evidence.__file__]
        },
        prompts=[
            evidence.checksum([old.SYSTEM, old.Reading.model_json_schema()]),
            evidence.checksum([new.SYSTEM, new.schema()]),
        ],
        schedule=[
            dict(day=d, product=s, code=contract(s, d), rep=j, sequence=list(order(i + j0, j)))
            for j in range(2)
            for i, d in enumerate(DAYS)
            for j0, s in enumerate(bench.PRODUCTS)
        ],
    )


def prepare(product, day):
    code = contract(product, day)
    q = code + " " + bench.PROMPT
    kw = dict(trade_date=day, symbol=code, task="structure_holdout_" + code + "_" + day, iv_mode="review")
    req = evidence.public_request(q, bench.CUT, **kw)
    packet = evidence.prepare(q, bench.CUT, **kw)
    old.bind(req, packet)
    s = packet["scope"]
    if (
        s["symbols"] != [code + ".SHF"]
        or s["day"] != day
        or s["as_of"] != bench.CUT
        or s["mode"] != "retrospective"
    ):
        raise ValueError("unexpected scope")
    facts = old.lock(packet)
    if old.inputs_for_model(packet, facts)[1]["question"] != q:
        raise ValueError("question drift")
    return dict(packet=packet, question=q, locked=facts)


def resolve():
    cases = {}
    for day in DAYS:
        for product in bench.PRODUCTS:
            k = product + "_" + day
            try:
                cases[k] = prepare(product, day)
            except (KeyError, ValueError, TypeError, ArithmeticError, OSError) as e:
                # Absence consumes both arms and both repeats. Do not change the date or contract.
                cases[k] = dict(unavailable=type(e).__name__, code=contract(product, day), day=day)
    return cases


def description(plan, cases):
    return dict(design=evidence.checksum(plan), inputs={k: evidence.checksum(v) for k, v in cases.items()})


def validate(root, plan, cases, pin):
    frozen = description(plan, cases)
    if (
        (root / "design.json").read_bytes() != encoded(plan)
        or evidence.checksum(frozen) != pin
        or (root / "preview.json").read_bytes() != encoded(frozen)
    ):
        raise ValueError("immutable trial mismatch")
    for k, v in cases.items():
        if (root / "inputs" / (k + ".json")).read_bytes() != encoded(v):
            raise ValueError("unpaired " + k)


def run_pair(root, task, item):
    key = task["product"] + "_" + task["day"]
    completed = 0
    for v in task["sequence"]:
        dest = root / "cells" / key / str(task["rep"]) / v
        dest.mkdir(exist_ok=False, parents=True)
        out = dict(case=key, rep=task["rep"], version=v, sequence=task["sequence"], execution_allowed=False)
        if "unavailable" in item:
            out.update(status="NO_PACKET", error=item["unavailable"], attempts=[])
        else:
            packet = item["packet"]
            out["packet_id"] = packet["packet_id"]
            if not (
                v in VERSIONS
                and item["locked"] == old.lock(packet)
                and packet["scope"]["day"] == task["day"]
                and packet["scope"]["symbols"] == [contract(task["product"], task["day"]) + ".SHF"]
            ):
                raise ValueError("cell mismatch")
            engine = old if v == VERSIONS[0] else new
            result = engine.review(packet, dest)
            rec = old.verify(dest, result["reference"], packet)
            if (
                rec.get("validation_version") != v
                or rec["execution_allowed"] is not False
                or len(rec["attempts"]) > 1
            ):
                raise ValueError("version mismatch")
            out.update(
                reference=result["reference"],
                status=rec["status"],
                error=rec["error"],
                attempts=rec["attempts"],
                seconds=rec["elapsed_s"],
            )
        bench.dump(dest / "result.json", out)
        completed += out["status"] == "EXPLAINED"
    print("pair", key, task["rep"], "audited", flush=True)
    return completed


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--stage", choices=["freeze", "preview", "live"], required=True)
    parser.add_argument("--pin")
    parser.add_argument("--jobs", choices=(1, 2, 3, 4), type=int, default=2)
    args = parser.parse_args()
    root = feedback.folder(args.out)
    plan = design(args.spec)
    if args.stage == "freeze":
        root.mkdir(exist_ok=False, parents=True)
        bench.dump(root / "design.json", plan)
        print("design", evidence.checksum(plan), len(plan["schedule"]), "pairs")
        return 0
    if (root / "design.json").read_bytes() != encoded(plan) or (root / "cells").exists() or not args.pin:
        raise ValueError("unfrozen or spent")
    if args.stage == "preview" and args.pin != evidence.checksum(plan):
        raise ValueError("wrong freeze pin")
    cases = resolve()
    frozen = description(plan, cases)
    if args.stage == "preview":
        for key, value in cases.items():
            bench.dump(root / "inputs" / (key + ".json"), value)
            print(
                key,
                value.get("packet", {}).get("packet_id", value.get("unavailable")),
                sum(x["status"] == "OK" for x in value.get("locked", {}).get("facts", {}).values()),
            )
        bench.dump(root / "preview.json", frozen)
        print("live pin", evidence.checksum(frozen))
        return 0
    validate(root, plan, cases, args.pin)
    (root / "cells").mkdir(exist_ok=False)
    good = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for rep in range(2):
            tasks = [t for t in plan["schedule"] if t["rep"] == rep]
            work = [pool.submit(run_pair, root, t, cases[t["product"] + "_" + t["day"]]) for t in tasks]
            good += sum(f.result() for f in work)
    print("complete", good, "scheduled", len(plan["schedule"]) * 2)
    return 0 if good == len(plan["schedule"]) * 2 else 2


if __name__ == "__main__":
    raise SystemExit(main())
