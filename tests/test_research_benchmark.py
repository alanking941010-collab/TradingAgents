from copy import deepcopy

import pytest

from tradingagents.local_research import research_benchmark as m


def test_pair_rules():
    truth = {k: dict(sign="POS", refs=["good"]) for k in m.TASKS}
    a: dict = dict(
        deepcopy(truth),
        reason="说明",
        falsifier="反证",
        direction="UNCLEAR",
        vol_view="UP",
        trade_supported=False,
    )
    a["basis"]["sign"] = "NEG"
    a["trend5"]["refs"] = ["wrong"]
    a["warrant"]["sign"] = "NA"
    z = m.score(a, truth)
    assert (
        z["basis"]["status"] == "wrong"
        and not z["trend5"]["verified"]
        and z["warrant"]["status"] == "omitted"
    )
    assert sum(x["verified"] for x in z.values()) == 5
    truth["warrant"] = dict(sign="NA", refs=[])
    a["warrant"]["refs"] = []
    assert m.score(a, truth)["warrant"]["verified"]
    assert all(x["status"] == "omitted" for x in m.score(None, truth).values())


def test_no_arbitrary_input_or_overwrite(tmp_path):
    with pytest.raises(ValueError):
        m.case("OTHER", m.DATES[0])
    with pytest.raises(ValueError):
        m.case("AU", "20261222")
    dst = tmp_path / "packet"
    m.dump(dst, dict(ok=True))
    with pytest.raises(FileExistsError):
        m.dump(dst, dict(ok=False))
    with pytest.raises(ValueError):
        m.checked(dict(packet_id="not matching", scope=dict(symbols=["AL2701.SHF"])))
