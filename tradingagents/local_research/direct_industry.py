"""Offline, as-of supplement for mainland aluminium. No writes or credentials."""

import datetime as dt
import json
import math
import re
from pathlib import Path

from .identity import digest
from .request import CST, clock

# Catalog identity must be checked separately: the Markdown API does not echo an ID.
EDB = {
    "S019064650": ("电解铝:加权平均完全成本:全国:当月值", "元/吨", "M"),
    "S019064701": ("电解铝:网电加权平均成本:全国:当月值", "元/吨", "M"),
    "S019064684": ("电解铝:自备电加权平均成本:全国:当月值", "元/吨", "M"),
    "S004227265": ("平均价:氧化铝:全国", "元/吨", "D"),
    "S004227271": ("平均价:氧化铝:山东", "元/吨", "D"),
    "S010596764": ("平均价:预焙阳极:山东", "元/吨", "D"),
    "S016452366": ("电解铝:开工率:全国:当月值", "%", "M"),
    "S016452372": ("氧化铝:开工率:全国:当月值", "%", "M"),
    "S000025650": ("铝材:产量:当月值", "万吨", "M"),
}


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def parse_edb(key, blob, cut, day):
    name, unit, freq = EDB[key]
    doc = json.loads(blob)
    known = clock(doc["observed"])
    check(known <= clock(cut) and known <= dt.datetime.now(CST), "late EDB vintage")
    hdr = doc["meta"]
    data = json.loads(doc["raw"])
    check(data["code"] == 1, "provider error")
    d = data["data"]
    (item,) = d["indicator_description"]
    check(
        (hdr["displayId"], hdr["indexName"], hdr["unit"], hdr["freq"]) == (key, name, unit, freq),
        "catalog mismatch",
    )
    check(
        (item["指标名称"], item["单位"], item["频率"], item["数据来源"])
        == (name, unit, freq, hdr["dataSource"]),
        "EDB mismatch",
    )
    check(
        key in doc["query"] and name in doc["query"] and not d.get("attrs"), "unexpected response structure"
    )
    start, end = re.findall(r"\d{4}-\d{2}-\d{2}", doc["query"])
    lines = d["answer"].strip().splitlines()
    check(
        lines[0] == f"|日期|{name}（单位：{unit}）|" and lines[1] == "|---|---|" and 2 < len(lines) <= 102,
        "table header or truncation",
    )
    values = {}
    for line in lines[2:]:
        stamp, s = line.strip("|").split("|")
        date = dt.date.fromisoformat(stamp)
        v = float(s)
        check(
            stamp not in values and start <= stamp <= end and date <= known.date() and stamp <= day,
            "date bounds",
        )
        check(math.isfinite(v) and v > 0 and (unit != "%" or v <= 100), "invalid observation")
        check(freq != "M" or (date + dt.timedelta(days=1)).day == 1, "non month-end")
        values[stamp] = v
    check(max(values).replace("-", "") <= item["终止日期"], "metadata cutoff")
    return dict(
        key=key,
        name=name,
        source=item["数据来源"],
        quality="metadata_match_no_echoed_id",
        unit=unit,
        frequency=freq,
        known_at=known.isoformat(),
        catalog_end=hdr["endDate"],
        catalog_lag=hdr["endDate"] < max(values).replace("-", ""),
        values=dict(sorted(values.items())),
        sha256=digest(blob),
    )


def disclosed(rows, cut, day, root):
    seen = set()
    out = []
    for row in rows:
        key = (row["source"], row["metric"], row["period_end"], row["scope"])
        check(key not in seen, "duplicate disclosure")
        seen.add(key)
        if dt.date.fromisoformat(row["period_end"]) > dt.date.fromisoformat(day) or max(
            clock(row["published"]), clock(row["observed"])
        ) > clock(cut):
            continue
        file = root / row["file"]
        check(
            file.resolve().parent == root.resolve()
            and not file.is_symlink()
            and digest(file.read_bytes()) == row["sha256"],
            "source changed",
        )
        check(
            row["unit"] in ("元/吨", "元/度", "度/吨", "吨", "万吨", "%", "元", "个百分点", "定性")
            and row["source"].startswith(("https://static.cninfo.com.cn/", "https://news.metal.com/")),
            "unapproved units or source",
        )
        check(
            type(row["value"]) in (float, int) and math.isfinite(row["value"])
            if row["unit"] != "定性"
            else bool(row["value"]),
            "invalid fact",
        )
        check(
            row["period_end"] <= row["published"][:10]
            and clock(row["published"]) <= clock(row["observed"]) <= dt.datetime.now(CST),
            "chronology",
        )
        out.append(row)
    return out


def pair_margin(rows):
    groups = {}
    out = []
    for x in rows:
        key = (x["scope"], x["period_end"], x["source"])
        groups.setdefault(key, {})[x["metric"]] = x
    for (scope, period, source), items in groups.items():
        for rev, cost, unit in [("销售单价", "单位成本", "元/吨"), ("营业收入", "营业成本", "元")]:
            if not {rev, cost, "毛利率"} <= items.keys():
                continue
            a, b, c = [items[k] for k in (rev, cost, "毛利率")]
            check(a["unit"] == b["unit"] == unit and c["unit"] == "%" and a["value"] > 0, "margin unit")
            gross = a["value"] - b["value"]
            ratio = 100 * gross / a["value"]
            check(abs(ratio - c["value"]) <= 0.011, "margin identity")
            if all(k in items for k in ["氧化铝耗用成本", "阳极耗用成本", "电力耗用成本", "其他"]):
                parts = [items[k] for k in ("氧化铝耗用成本", "阳极耗用成本", "电力耗用成本", "其他")]
                check(
                    all(t["unit"] == unit for t in parts)
                    and abs(sum(t["value"] for t in parts) - b["value"]) <= 0.02,
                    "cost identity",
                )
            out.append(
                dict(
                    scope=scope,
                    period=period,
                    source=source,
                    gross=round(gross, 2),
                    unit=unit,
                    gross_margin_pct=round(ratio, 2),
                )
            )
    return out


def reconcile(rows):
    groups = {}
    differences = []
    for x in rows:
        key = (x["scope"], x["period_end"], x["source"])
        groups.setdefault(key, {})[x["metric"]] = x
    for (scope, period, source), values in groups.items():
        names = ("A00月均价", "行业含税完全成本", "行业报告利润")
        if not set(names) <= values.keys():
            continue
        check(all(values[k]["unit"] == "元/吨" for k in names), "cost unit")
        price, cost, reported = (values[k]["value"] for k in names)
        differences.append(
            dict(
                scope=scope,
                period=period,
                source=source,
                price=price,
                cost=cost,
                reported=reported,
                arithmetic=round(price - cost, 2),
                gap=round(price - cost - reported, 2),
                reconciled=abs(price - cost - reported) < 0.01,
            )
        )
    return differences


def load(root, day, cut, pin):
    root = Path(root)
    day = dt.date.fromisoformat(day).isoformat()
    matches = [f for f in root.glob("registry*.json") if not f.is_symlink() and digest(f.read_bytes()) == pin]
    check(len(matches) == 1, "source pin mismatch")
    raw = matches[0].read_bytes()
    check(digest(raw) == pin, "untrusted sources")
    check(dt.date.fromisoformat(day) <= clock(cut).date(), "future day")
    manifest = json.loads(raw)
    edb = []
    missing = []
    for k in EDB:
        f = root / ("obs_" + k + ".json")
        if not f.is_file():
            missing.append(k + ":unavailable")
            continue
        blob = f.read_bytes()
        check(digest(blob) == manifest["edb"][k], "vintage changed")
        doc = json.loads(blob)
        if clock(doc["observed"]) > clock(cut):
            missing.append(k + ":late")
            continue
        if "meta" not in doc:
            doc["meta"] = manifest["catalog"][k]
            row = parse_edb(k, json.dumps(doc).encode(), cut, day)
            row["sha256"] = digest(blob)
        else:
            row = parse_edb(k, blob, cut, day)
        edb.append(row)
    facts = disclosed(manifest["disclosed"], cut, day, root)
    return dict(
        day=day,
        as_of=cut,
        series=edb,
        disclosures=facts,
        company_gross=pair_margin(facts),
        industry_reconciliation=reconcile(facts),
        missing=missing,
        limits=[
            "NO_CURRENT_PLANT_BILL",
            "NO_CURRENT_NATIONAL_ORDER_TONNAGE",
            "NO_COMMON_TAX_BASIS_FOR_BENCHMARK_SPREAD",
            "NOT_FOR_ORDER_ENTRY",
        ],
    )
