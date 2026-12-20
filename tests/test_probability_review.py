import pytest

from tests.test_locked_review import fixture, seal
from tradingagents.local_research import probability_review as p


def data():
    return dict(
        symbol="AL2701.SHF",
        as_of="2026-12-19T07:15:31+08:00",
        facts={k: dict(status="OK", refs=[k]) for k in ("basis", "iv_day")},
    )


def draft(**kw):
    item = dict(
        status="FORECAST",
        low=25,
        middle=45,
        high=30,
        support="basis",
        counter="iv_day",
        confidence="low",
        gap="event_timing",
        why="若交割压力持续，货源紧张可能抬升风险补偿。",
        challenge="若报价变动主要源自流动性，溢价可能很快消退。",
    )
    return {k: dict(item, **kw) for k in p.AXES}


@pytest.mark.parametrize(
    "change",
    [
        dict(low=True),
        dict(high=30.0),
        dict(low=24),
        dict(low=-1, high=56),
        dict(extra="bad"),
        dict(support="unknown"),
        dict(counter="basis"),
        dict(confidence="none"),
        dict(gap=""),
        dict(status="ABSTAIN"),
        dict(why="若报价偏紧，建议买入虚值看涨以获取收益。"),
        dict(why="若预期持续，递延流动性可能推动期权风险溢价。"),
    ],
)
def test_independent_reject(change):
    r = draft()
    r["price"].update(change)
    v = p.validate(r, data())
    assert v["price"]["status"] == "INVALID" and v["iv"]["prob"] == [0.25, 0.45, 0.3]


def test_no_quiet_mass_or_hallucinated_evidence():
    x = data()
    x["facts"]["basis"]["refs"] = []
    assert p.validate(draft(), x)["price"]["status"] == "INVALID"
    z = draft(status="ABSTAIN", confidence="none", low=0, middle=0, high=0)
    assert p.validate(z, data())["rv"]["status"] == "ABSTAIN" and p.validate(z, data())["rv"]["prob"] is None
    assert p.validate(dict(z, trade=True), data())["iv"]["status"] == "INVALID"


def test_research_no_order(tmp_path, monkeypatch):
    from tradingagents import finance_policy

    monkeypatch.setattr(finance_policy, "read_policy", lambda: ([("first", "only")], 15))

    def primary(payload, event):
        event["model"] = "only"
        assert event["version"] == p.VERSION
        return draft()

    monkeypatch.setattr(p.core, "primary", primary)
    res = p.research(seal(fixture()), tmp_path)
    assert (
        res["mode"] == "RESEARCH_ONLY"
        and res["items"]["price"]["prob"] == [0.25, 0.45, 0.3]
        and not res["execution_allowed"]
    )

    def fail(*args):
        raise OSError("private")

    monkeypatch.setattr(p.core, "primary", fail)
    x = p.ask(data(), "only")
    assert len(x["attempts"]) == 1 and not x["raw"] and "private" not in str(x)


def test_primary_is_pinned(monkeypatch):
    from tradingagents import finance_policy

    monkeypatch.setattr(finance_policy, "read_policy", lambda: ([("first", "other")], 15))
    with pytest.raises(ValueError):
        p.ask(data(), "only")


@pytest.mark.parametrize(
    "line,ok",
    [
        ("若过去几日价格波动收敛，则未来波动未必能立刻放大。", True),
        ("若风险偏好突然变化，未来波动可能立即放大，立即买入期权。", False),
        ("若近三日反弹延续，波动区间或继续收敛，可能支持震荡。", True),
        ("若近五日反弹延续，波动区间或继续收敛，可能支持震荡。", False),
        ("若近三日反弹延续，买入三手看涨可能缓解风险。", False),
        ("若近三日波动可能立刻放大，则立刻跟随套保盘。", False),
    ],
)
def test_bound_period_and_market_adverb(line, ok):
    x = data()
    x["facts"]["return3"] = dict(status="OK", refs=["return3"])
    z = draft(support="return3", why=line)
    assert (p.validate(z, x)["price"]["status"] == "FORECAST") is ok
    z = draft(counter="return3", why="若近三日反弹延续，波动区间或继续收敛，可能支持震荡。")
    assert p.validate(z, x)["price"]["status"] == "INVALID"
