"""Offline portfolio, information cutoff and independent memory/checkpoint regressions."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TypedDict

import pytest

from tradingagents.local_research import active_request, export_panel, render_brief, research, route
from tradingagents.local_research.identity import persist

AT = "2026-12-17T09:00:00+08:00"
DAY = "20261216"


@pytest.fixture
def sample(tmp_path, monkeypatch):
    db = tmp_path / "tiny.db"
    with sqlite3.connect(db) as c:
        for tbl, code, px in [("raw_daily", "600001.SH", 10), ("raw_fund_daily", "513310.SH", 2)]:
            c.execute(f"create table {tbl}(ts_code,trade_date,close,_ingested_at)")
            for date, k in [("20261216", 1), ("20261217", 2)]:
                c.execute(
                    f"insert into {tbl} values(?,?,?,?)",
                    (code, date, px * k, "2026-12-" + date[-2:] + "T18:00:00+08:00"),
                )
    monkeypatch.setenv("TRADINGAGENTS_TUSHARE_DB", str(db))
    obj = {
        "snapshot_date": "20261216",
        "known_at": "2026-12-16T20:00:00+08:00",
        "positions": [
            {"code": "600001.SH", "qty": 100, "kind": "stock", "financed": 40, "own": 60, "sector": "A"},
            {"code": "513310.SH", "qty": 250, "kind": "etf", "financed": 0, "own": 250, "sector": "B"},
        ],
        "balance": {"market_value": 1500, "cash": 100, "financing_debt": 600, "net_assets": 1000},
    }

    def write():
        path = tmp_path / "snapshot.json"
        path.write_text(json.dumps(obj), encoding="utf8")
        os.utime(path, (1700000000, 1700000000))
        return path

    return obj, write, db


def report(sample, **kwargs):
    return research("我的组合", AT, trade_date=DAY, account=sample[1](), **kwargs)


def test_debt_weights_exposure_and_privacy(sample, tmp_path):
    p = report(sample)
    assert p["status"] == "OK"
    d = p["data"]
    b = d["snapshot_balance"]
    v = d["valuation"]
    assert (
        b["financing_debt"] == 600
        and b["cash"] == 100
        and b["net_debt"] == 500
        and v["financed_share_mv"] == 400
    )
    assert v["market_value"] == 1500 and v["net_assets"] == 1000 and v["market_value_to_nav"] == 1.5
    assert sum(row["weight_mv"] for row in d["positions"]) == pytest.approx(1)
    assert sum(row["weight_nav"] for row in d["positions"]) == pytest.approx(1.5)
    assert v["hhi"] == pytest.approx(5 / 9) and v["long_only_loss_if_down_1pct"] == 15
    assert sum(x["market_value"] for x in v["by_sector"].values()) == 1500
    for op in (lambda: render_brief(p), lambda: export_panel(p, tmp_path / "private")):
        with pytest.raises(ValueError):
            op()
    assert not (tmp_path / "private").exists()
    with pytest.raises(ValueError):
        research("铜 IV", AT, account=sample[1]())


def test_estimate_is_not_reported_cash_or_gross(sample):
    obj, write, db = sample
    del obj["balance"]
    obj["_account_metrics_20261216"] = [
        " 总市值 1,500.00 元；",
        "【融资敞口】个股仓位合计 150.00%",
        "反解净资产",
    ]
    p = report(sample)
    b = p["data"]["snapshot_balance"]
    assert (
        b["net_assets"] == 1000 and b["net_debt"] == 500 and b["cash"] is None and b["financing_debt"] is None
    )
    assert "ESTIMATED_NAV_AND_NET_DEBT" in p["limits"]
    obj.pop("_account_metrics_20261216")
    p = report(sample)
    assert p["data"]["valuation"]["market_value_to_nav"] is None


def test_stale_and_invisible(sample):
    obj, write, db = sample
    assert research("持仓", AT, account=write())["data"]["valuation"] is None
    p = research("持仓", "2026-12-17", account=write())
    v = p["data"]["valuation"]
    assert v["market_value"] == 3000 and v["net_assets"] is None and v["market_value_to_nav"] is None
    assert all(x["weight_nav"] is None for x in p["data"]["positions"])
    assert "FROZEN_QUANTITIES_NOT_CURRENT_HOLDINGS" in p["limits"]
    for t in ("2026-12-15", "2026-12-16T19:59:59+08:00"):
        p = research("组合", t, account=write())
        assert not p["data"] and p["status"] == "NEEDS_INPUT"
    with sqlite3.connect(db) as c:
        c.execute("delete from raw_fund_daily where trade_date='20261216'")
    p = report(sample)
    assert p["data"]["valuation"] is None and "INCOMPLETE_SAME_DAY_PRICES" in p["limits"]


@pytest.mark.parametrize("bad", ["qty", "negative", "duplicate", "debt", "nav", "nan", "future", "market"])
def test_reject_dirty_snapshot(sample, bad):
    obj, write, db = sample
    if bad == "duplicate":
        obj["positions"].append(obj["positions"][0])
    if bad == "qty":
        obj["positions"][0]["own"] = 1
    if bad == "negative":
        obj["positions"][0]["qty"] = -1
    if bad == "debt":
        obj["balance"]["financing_debt"] = -4
    if bad == "nav":
        obj["balance"]["net_assets"] = 2000
    if bad == "nan":
        obj["balance"]["cash"] = "NaN"
    if bad == "future":
        obj["snapshot_date"] = "20261218"
    if bad == "market":
        obj["balance"].update(market_value=1700, net_assets=1200)
    p = report(sample)
    assert p["status"] == "NEEDS_INPUT" and not p["sources"] and not p["data"]


def test_protection_never_calls_graph(sample, tmp_path):
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    g = TradingAgentsGraph.__new__(TradingAgentsGraph)
    state, decision = g.propagate("PORTFOLIO", DAY, question="用ETF期权保护持仓", account=sample[1]())
    assert decision is None and state["research"]["data"]["positions"]
    assert state["research"]["limits"] == ["ETF_CHAIN_AND_HEDGE_TERMS_REQUIRED"]
    assert not (tmp_path / "checkpoints").exists()


def test_task_digest_namespaces():
    ids = [
        route(q, d, task=t)["task_id"]
        for q, d, t in [
            ("铜供需", AT, None),
            ("铜 IV", AT, None),
            ("铜供需", AT, "parallel"),
            ("铜供需", "20261216", None),
            ("铜库存", AT, None),
        ]
    ]
    assert len(set(ids)) == len(ids) and ids[0] == route("铜供需", "2026-12-17T01:00:00+00:00")["task_id"]


def test_same_request_resume_and_snapshot_mismatch(sample, tmp_path):
    root = tmp_path / "private"
    a = report(sample, task="../../alpha")
    b = report(sample, task="beta")
    persist(a, root, note="X")
    persist(b, root, note="Y")
    assert persist(a, root, resume=True)["local_state"]["notes"] == ["X"]
    assert persist(b, root, resume=True)["local_state"]["notes"] == ["Y"]
    with pytest.raises(ValueError):
        persist(a, root)
    obj = sample[0]
    obj["positions"][0].update(financed=41, own=59)
    other = report(sample, task="../../alpha")
    assert a["task_id"] != other["task_id"]
    with pytest.raises(ValueError):
        persist(other, root, resume=True)
    with pytest.raises(ValueError):
        persist(dict(a, data={}), root, resume=True)
    assert len(list(root.glob("*/checkpoint.json"))) == 2
    x = root / a["task_id"] / "checkpoint.json"
    y = root / b["task_id"] / "checkpoint.json"
    x.write_bytes(y.read_bytes())
    with pytest.raises(ValueError):
        persist(a, root, resume=True)


def test_dated_graph_crash_resume_and_memory_isolation(tmp_path):
    from langgraph.graph import END, StateGraph

    from tradingagents.agents.utils.memory import TradingMemoryLog
    from tradingagents.graph.checkpointer import has_checkpoint
    from tradingagents.graph.trading_graph import TradingAgentsGraph

    class State(TypedDict):
        marker: str
        final_trade_decision: str

    visited = []
    fail = [True]

    def first(state):
        visited.append(active_request()["intent"])
        return {"marker": visited[-1]}

    def second(state):
        if fail[0]:
            fail[0] = False
            raise RuntimeError("offline simulated stop")
        return {"final_trade_decision": "Rating: Hold / " + state["marker"]}

    flow = StateGraph(State)
    flow.add_node("one", first)
    flow.add_node("two", second)
    flow.set_entry_point("one")
    flow.add_edge("one", "two")
    flow.add_edge("two", END)
    cfg = {
        "data_cache_dir": str(tmp_path / "cache"),
        "results_dir": str(tmp_path / "runs"),
        "memory_log_path": str(tmp_path / "old.md"),
        "checkpoint_enabled": True,
    }
    graph = TradingAgentsGraph.__new__(TradingAgentsGraph)
    graph.config = cfg
    graph.memory_log = TradingMemoryLog(cfg)
    graph.debug = False
    graph.propagator = SimpleNamespace(
        create_initial_state=lambda *a, **k: {"marker": "initial", "final_trade_decision": ""},
        get_graph_args=lambda: {"config": {}},
    )
    graph.workflow = flow
    graph.graph = flow.compile()
    graph.process_signal = lambda x: x
    graph._log_state = lambda *args: None
    day = "2026-12-16"
    with pytest.raises(RuntimeError, match="offline simulated stop"):
        graph.propagate("CU", day, intent="commodity")
    assert active_request() is None
    cache = list((tmp_path / "cache" / "research_tasks").iterdir())[0]
    assert has_checkpoint(cache, "CU", day)
    assert graph.propagate("CU", day, intent="options")[0]["marker"] == "options"
    assert has_checkpoint(cache, "CU", day)
    assert graph.propagate("CU", day, intent="commodity")[0]["marker"] == "commodity"
    assert not has_checkpoint(cache, "CU", day) and visited == ["commodity", "options"]
    memories = list((tmp_path / "research_tasks").glob("*/old.md"))
    assert len(memories) == 2
    assert all(("commodity" in p.read_text()) != ("options" in p.read_text()) for p in memories)
    assert not (tmp_path / "old.md").exists() and graph.config == cfg and active_request() is None


def test_private_cli_does_not_export(sample, tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/research_local.py"
    args = [
        sys.executable,
        "-B",
        str(script),
        "我的组合",
        "--account",
        str(sample[1]()),
        "--as-of",
        AT,
        "--trade-date",
        DAY,
    ]
    for flags in (["--format", "ta-brief"], ["--alpha-snapshot", str(tmp_path / "x")]):
        out = subprocess.run(args + flags, capture_output=True, text=True)
        assert out.returncode != 0 and not out.stdout and not (tmp_path / "x").exists()


def test_debate_requests_not_mixed(tmp_path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    seen = []

    def fake(*, pack, config, selected_analysts, checkpoint_dir):
        seen.append((str(checkpoint_dir), config["memory_log_path"]))
        return {"final_state": {"final_trade_decision": "Hold"}, "decision": "Hold"}

    provider = build_live_agent_debate_provider(graph_runner=fake, checkpoint_dir=tmp_path)
    for task in ("one", "two", "one"):
        provider({"task": task, "product": "CU", "trade_date": "2026-12-16"})
    assert seen[0] == seen[2] and seen[0][0] != seen[1][0] and seen[0][1] != seen[1][1]
    with pytest.raises(ValueError):
        provider({"modules": ["portfolio"], "product": "CU", "trade_date": "2026-12-16"})
