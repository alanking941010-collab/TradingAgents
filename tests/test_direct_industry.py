import json

import pytest

from tradingagents.local_research import direct_industry as di


def edb():
    key = "S019064650"
    name, unit, freq = di.EDB[key]
    row = dict(
        query=f"{key} {name} 2025-01-01至2025-01-31",
        observed="2025-02-03T12:00:00+08:00",
        meta=dict(displayId=key, indexName=name, unit=unit, freq=freq, dataSource="test", endDate="20250131"),
    )
    data = dict(
        indicator_description=[
            dict(指标名称=name, 单位=unit, 频率=freq, 数据来源="test", 终止日期="20250131")
        ],
        answer=f"|日期|{name}（单位：元/吨）|\n|---|---|\n|2025-01-31|1|",
    )
    row["raw"] = json.dumps(dict(code=1, data=data), ensure_ascii=False)
    return row


def test_vintage():
    def run(z, cut="2025-02-04"):
        return di.parse_edb("S019064650", json.dumps(z).encode(), cut, "2025-01-31")

    z = edb()
    assert run(z)["values"] == {"2025-01-31": 1}
    with pytest.raises(ValueError):
        run(z, "2025-02-02")
    for a, b in [
        ("元/吨", "元/度"),
        ("2025-01-31", "2025-01-30"),
        ("31|1|", "31|nan|"),
        ("31|1|", "31|1|\\n|2025-01-31|1|"),
    ]:
        with pytest.raises(ValueError):
            run(dict(z, raw=z["raw"].replace(a, b)))
    with pytest.raises(ValueError):
        run(dict(z, meta=dict(z["meta"], displayId="X")))


def test_company_cohort():
    facts = [
        dict(scope="x", period_end="2025-01-31", source="x", metric=k, value=v, unit=u)
        for k, v, u in [("销售单价", 5, "元/吨"), ("单位成本", 4, "元/吨"), ("毛利率", 20, "%")]
    ]
    assert di.pair_margin(facts)[0]["gross"] == 1
    assert di.pair_margin([*facts[:2], dict(facts[2], scope="y")]) == []
    with pytest.raises(ValueError):
        di.pair_margin([*facts[:2], dict(facts[2], value=25)])
    with pytest.raises(ValueError):
        di.pair_margin([dict(facts[0], unit="元"), *facts[1:]])


def test_disclosure_does_not_force_reporting_identity():
    rows = [
        dict(scope="industry", source="s", period_end="2025-01-31", unit="元/吨", metric=k, value=v)
        for k, v in [("A00月均价", 9), ("行业含税完全成本", 5), ("行业报告利润", 3)]
    ]
    record = di.reconcile(rows)[0]
    assert not record["reconciled"] and record["gap"] == 1 and record["reported"] == 3
    assert di.reconcile([*rows[:2], dict(rows[2], period_end="2025-02-28")]) == []
