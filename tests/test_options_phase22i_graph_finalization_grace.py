"""Phase 22I graph-live-safe finalization grace tests."""

from __future__ import annotations

import time
from pathlib import Path

_COMPLETE_SECTION_TITLES = [
    "Market Analyst",
    "Bull/Bear Research Debate",
    "Research Manager",
    "Trader",
    "Risk Debate",
    "Portfolio Manager",
]


def _complete_final_state(*, product: str = "CU", trade_date: str = "2026-05-08") -> dict:
    return {
        "company_of_interest": product,
        "trade_date": trade_date,
        "market_report": "市场分析师完整报告。",
        "investment_debate_state": {
            "history": "多空研究辩论完整记录。",
            "judge_decision": "研究经理完整结论。",
        },
        "trader_investment_plan": "交易员完整计划。",
        "risk_debate_state": {
            "history": "风险辩论完整记录。",
            "judge_decision": "组合经理最终建议：观望，等待波动率回落后再评估。",
        },
        "final_trade_decision": "组合经理最终建议：观望，等待波动率回落后再评估。",
        "messages": [],
    }


def _write_complete_checkpoint(*, pack: dict, checkpoint_dir: str | Path | None) -> None:
    from tradingagents.options.agent_debate import write_agent_debate_checkpoint

    write_agent_debate_checkpoint(
        checkpoint_dir,
        pack=pack,
        debate={
            "debate_type": "tradingagents_graph_debate",
            "source": "unit_test_complete_checkpoint",
            "status": "partial",
            "symbol": pack["product"],
            "trade_date": pack["trade_date"],
            "final_decision": "组合经理最终建议：观望，等待波动率回落后再评估。",
            "sections": [
                {"title": title, "content": f"{title} 已完成。"}
                for title in _COMPLETE_SECTION_TITLES
            ],
        },
        progress_event={
            "event_index": 9,
            "elapsed_seconds": 256.0,
            "completed_sections": _COMPLETE_SECTION_TITLES,
            "tool_call_names": [],
        },
    )


def _complete_checkpoint_then_return_during_grace_runner(
    *,
    pack: dict,
    config: dict,  # noqa: ARG001
    selected_analysts: list[str],  # noqa: ARG001
    checkpoint_dir: str | Path | None = None,
):
    _write_complete_checkpoint(pack=pack, checkpoint_dir=checkpoint_dir)
    time.sleep(0.2)
    return {
        "final_state": _complete_final_state(product=pack["product"], trade_date=pack["trade_date"]),
        "decision": "processed:观望",
    }


def _complete_checkpoint_then_hang_past_grace_runner(
    *,
    pack: dict,
    config: dict,  # noqa: ARG001
    selected_analysts: list[str],  # noqa: ARG001
    checkpoint_dir: str | Path | None = None,
):
    _write_complete_checkpoint(pack=pack, checkpoint_dir=checkpoint_dir)
    time.sleep(2)
    return {
        "final_state": _complete_final_state(product=pack["product"], trade_date=pack["trade_date"]),
        "decision": "processed:too-late",
    }


def test_complete_checkpoint_gets_finalization_grace_before_timeout_fallback(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={"llm_provider": "kimi-coding"},
        timeout_seconds=0.05,
        timeout_fallback=True,
        finalization_grace_seconds=1.0,
        graph_runner=_complete_checkpoint_then_return_during_grace_runner,
        checkpoint_dir=tmp_path,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert debate["status"] == "success"
    assert debate["source"] == "tradingagents_graph_live"
    assert debate["processed_signal"] == "processed:观望"
    assert debate["final_decision"] == "组合经理最终建议：观望，等待波动率回落后再评估。"
    assert any(section["title"] == "Portfolio Manager" for section in debate["sections"])


def test_complete_checkpoint_promotes_after_finalization_grace_expires(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    started = time.monotonic()
    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={"llm_provider": "kimi-coding"},
        timeout_seconds=0.05,
        timeout_fallback=True,
        finalization_grace_seconds=0.1,
        graph_runner=_complete_checkpoint_then_hang_past_grace_runner,
        checkpoint_dir=tmp_path,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert time.monotonic() - started < 1.5
    assert debate["status"] == "checkpoint_complete"
    assert debate["source"] == "tradingagents_graph_live_checkpoint_complete"
    assert debate["partial_checkpoint"]["complete"] is True
    assert debate["final_decision"] == "组合经理最终建议：观望，等待波动率回落后再评估。"
