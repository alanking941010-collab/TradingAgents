"""Forward batch: no network except the explicit register --live step."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research import forward_evaluation as fw


def main():
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("stage", choices=["freeze", "verify", "register", "score"])
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--pin")
    p.add_argument("--live", action="store_true")
    a = p.parse_args()
    if (a.stage == "register") != a.live or (a.stage != "freeze") != bool(a.pin):
        p.error("require pin after freeze and --live only for register")
    if a.stage == "freeze":
        print("design", fw.freeze(a.root))
        return 0
    if a.stage == "register":
        print("seal", fw.register(a.root, a.pin))
        return 0
    if a.stage == "verify":
        plan, answers = fw.verify(a.root, a.pin)
        for k, v in answers.items():
            print(
                k,
                plan["arms"][k]["payload"]["dates"],
                v["attempts"],
                {a: i["status"] for a, i in v["items"].items()},
            )
        return 0
    report = fw.score(a.root, a.pin)
    print(fw.render(report))
    if any(x["status"] == "PENDING" for x in report["results"].values()):
        return 2
    key = fw.feedback.write(a.root, report)
    print("assessment", key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
