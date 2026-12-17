import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tradingagents.local_research.critic import SPEC, samples, snapshot
from tradingagents.local_research.feedback import stamp
from tradingagents.local_research.identity import digest, encoded

p = Path(sys.argv[1]).resolve()
if p.is_relative_to(Path(__file__).resolve().parents[1]):
    raise ValueError("outside repository only")
p.mkdir(parents=True, exist_ok=False)
obs = snapshot("2026-12-17T21:27:27+08:00")
tr, te, sk = samples(obs)
print("verified", len(obs["calendar"]), len(tr), len(te), len(sk), tr[-1][:2], te[0][:2], te[-1][:2])
assert len(tr) >= 20 and len(te) >= 10
for name, value in [
    ("observations", obs),
    (
        "frozen",
        dict(
            design=SPEC,
            input_digest=digest(encoded(obs)),
            registered_at=stamp(),
            train=tr,
            test=te,
            excluded=sk,
        ),
    ),
]:
    with (p / (name + ".json")).open("xb") as w:
        w.write(encoded(value))
