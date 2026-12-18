import copy
import math
import sqlite3
from contextlib import closing
from statistics import NormalDist

import pytest

from tradingagents.local_research import iv_history as hist


def fixture():
    def price(k, cp, f, sig):
        t = 7 / 252
        w = sig * math.sqrt(t)
        d = (math.log(f / k) + 0.5 * w * w) / w
        cdf = NormalDist().cdf
        return math.exp(-0.015 * t) * cp * (f * cdf(cp * d) - k * cdf(cp * (d - w)))

    data = dict(
        day="20261216",
        symbol="CU2701",
        expiry="20261225",
        sessions=7,
        method=hist.VERSION,
        blocked=[],
        future=dict(close=91500, settle=91700),
        reference=dict(close=91500, settle=91700),
        quotes=[],
    )
    for cp in [1, -1]:
        for strike in [90000, 92000, 94000]:
            side = "C" if cp == 1 else "P"
            data["quotes"].append(
                dict(
                    strike=strike,
                    code="CU2701" + side + str(strike) + ".SHF",
                    side=side,
                    expiry=data["expiry"],
                    vol=20,
                    close=price(strike, cp, 91500, 0.26),
                    settle=price(strike, cp, 91700, 0.29),
                )
            )
    return data


def test_only_one_basis_per_chain():
    data = fixture()
    assert hist.value(data, "close")["iv"] == pytest.approx(0.26)
    assert hist.value(data, "settle")["iv"] == pytest.approx(0.29)
    data["quotes"][0]["close"] = 1
    invalid = hist.value(data, "close")
    assert not invalid["valid"] and invalid["iv"] is None and "AT_OR_BELOW_INTRINSIC" in invalid["errors"]
    assert hist.value(data, "settle")["iv"] == pytest.approx(0.29)
    data["reference"]["settle"] += 1
    assert hist.value(data, "settle")["errors"] == ["MISMATCHED_SETTLE"]
    with pytest.raises(ValueError):
        hist.value(data, "auto")


@pytest.mark.parametrize(
    "attr,value", [("code", "CU2702C90000.SHF"), ("expiry", "20261226"), ("side", "P"), ("strike", 90100)]
)
def test_wrong_leg_blocks_both(attr, value):
    data = fixture()
    data["quotes"][0][attr] = value
    for basis in ["close", "settle"]:
        assert not hist.value(data, basis)["valid"]


def test_version_cutoffs_dedup_and_revisions(tmp_path):
    f = tmp_path / "isolated.sqlite3"
    d = fixture()
    t1 = "2026-12-16T16:00:00.200000+08:00"
    t2 = "2026-12-17T16:00:00.100000+08:00"
    new = copy.deepcopy(d)
    new["quotes"][0]["vol"] = 21
    with closing(hist.open_store(f)) as c:
        assert hist.put_version(c, d, t1)
        assert not hist.put_version(c, d, "2026-12-16T16:00:00.300000+08:00")
        assert hist.put_version(c, new, t2)
        c.commit()
        for q in ["delete from versions", "update versions set observed=observed"]:
            with pytest.raises(sqlite3.IntegrityError):
                c.execute(q)
        with pytest.raises(ValueError):
            hist.put_version(c, d, t1)
    assert hist.lookup(f, "CU2701", "20261216", "2026-12-16T16:00:00.199999+08:00") is None
    assert hist.lookup(f, "CU2701", "20261216", t1)["data"] == d
    assert hist.lookup(f, "CU2701.SHF", "20261216", t2)["data"] == new
    assert hist.lookup(f, "CU2701", "20261216", t2, True)["data"] == d
    assert hist.lookup(f, "CU2701", "20261216", "2026-12-16T15:00:00+08:00", True) is None
    with pytest.raises(ValueError):
        hist.lookup(f, "CU2701", "20261216", "2026-12-17T15:00:00")


def test_provenance_guard_and_no_prod_reuse(tmp_path):
    file = tmp_path / "unrelated.sqlite3"
    with closing(sqlite3.connect(file)) as c:
        c.execute("create table other(x)")
    with pytest.raises(ValueError):
        hist.open_store(file)
    with pytest.raises(ValueError):
        hist.open_store(tmp_path / "anything.db")


def test_cannot_replace_version_or_batch(tmp_path):
    path = tmp_path / "archive.sqlite3"
    with closing(hist.open_store(path)) as c:
        hist.put_version(c, fixture(), "2026-12-16T16:00:00.230000+08:00")
        c.execute("insert into batches values('1','{}')")
        c.commit()
        for table in ("versions", "batches"):
            with pytest.raises(sqlite3.IntegrityError):
                c.execute(f"insert or replace into {table} select * from {table}")


def test_paired_research_uses_frozen_input(tmp_path):
    from tradingagents.local_research import research

    file = tmp_path / "arch.sqlite3"
    d = fixture()
    d.update(
        calendar_patch=None,
        reference_source="test",
        series={k: hist.value(d, k) for k in ["close", "settle"]},
    )
    with closing(hist.open_store(file)) as c:
        hist.put_version(c, d, "2026-12-17T08:10:00.000000+08:00")
        c.commit()

    def packet(mode, basis):
        return research(
            "CU2701 IV",
            "2026-12-17T09:00:00+08:00",
            trade_date="20261216",
            iv_archive=file,
            iv_basis=basis,
            iv_mode=mode,
        )

    p = packet("review", "both")
    assert (
        p["status"] == "OK"
        and p["data"]["archived_iv_close"]["atm_iv"] == pytest.approx(0.26)
        and p["data"]["archived_iv_settle"]["atm_iv"] == pytest.approx(0.29)
    )
    assert p["task_id"] != packet("review", "settle")["task_id"] and packet("strict", "both")["limits"] == [
        "NO_VERSION_VISIBLE"
    ]
    with pytest.raises(ValueError):
        research("铜 IV", "20261217", trade_date="20261216", iv_archive=file)
