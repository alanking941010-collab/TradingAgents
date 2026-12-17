"""8F: fixed-design CPU model inside the existing offline AlphaLab namespace."""

import json
import math
import statistics
from pathlib import Path

from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


def train(obj):
    tr, te = obj["train"], obj["test"]
    if not (len(tr) >= 20 and len(te) >= 10 and max(x[1] for x in tr) < min(x[0] for x in te)):
        raise ValueError("overlap or short sample")
    model = make_pipeline(StandardScaler(), Ridge(alpha=obj["design"]["alpha"]))
    y = [x[3] for x in tr]
    model.fit([[x[2]] for x in tr], y)
    estimate = model.predict([[x[2]] for x in te])
    mu = statistics.mean(y)
    pred = [[t[0], t[1], t[3], float(v)] for t, v in zip(te, estimate, strict=True)]

    def loss(guess):
        return math.sqrt(sum((actual - guess(fit)) ** 2 for _, _, actual, fit in pred) / len(pred))

    m = dict(
        input_digest=obj["input_digest"],
        design=obj["design"],
        train_n=len(tr),
        test_n=len(te),
        last_train_label=tr[-1][1],
        first_test=te[0][0],
        last_label=te[-1][1],
        rmse=loss(float),
        mae=sum(abs(x[2] - x[3]) for x in pred) / len(pred),
        baseline_rmse=loss(lambda _: 0),
        mean_baseline_rmse=loss(lambda _: mu),
        coefficient=float(model[-1].coef_[0]),
        intercept=float(model[-1].intercept_),
    )
    return m, pred


if __name__ == "__main__":
    frozen = json.loads(Path("/input/frozen.json").read_bytes())
    m, p = train(frozen)
    d = Path("results")
    d.mkdir(exist_ok=True)
    for key, val in [("metrics", m), ("predictions", p)]:
        with (d / (key + ".json")).open("x") as fh:
            json.dump(val, fh, allow_nan=False)
