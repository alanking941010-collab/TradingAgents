"""Phase 22J live graph failure diagnostics tests."""

from __future__ import annotations

from pathlib import Path


def _connection_error_runner(
    *,
    pack: dict,
    config: dict,
    selected_analysts: list[str],
    checkpoint_dir: str | Path | None = None,
):
    from tradingagents.options.agent_debate import write_agent_debate_checkpoint

    write_agent_debate_checkpoint(
        checkpoint_dir,
        pack=pack,
        debate={
            "debate_type": "tradingagents_graph_debate",
            "source": "unit_test_partial_before_failure",
            "status": "partial",
            "symbol": pack["product"],
            "trade_date": pack["trade_date"],
            "final_decision": "",
            "sections": [],
        },
        progress_event={
            "event_index": 5,
            "elapsed_seconds": 35.709,
            "completed_sections": [],
            "tool_call_names": ["get_indicators"],
            "message_type": "ToolMessage",
            "message_content_length": 2558,
        },
    )
    raise RuntimeError("APIConnectionError: Connection error.")


def test_failed_debate_includes_provider_model_base_url_error_and_last_event_diagnostics(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={
            "llm_provider": "kimi-coding",
            "deep_think_llm": "kimi-k2.6",
            "quick_think_llm": "kimi-k2.6",
        },
        timeout_seconds=30,
        timeout_fallback=True,
        graph_runner=_connection_error_runner,
        checkpoint_dir=tmp_path,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert debate["status"] == "failed"
    diagnostics = debate["diagnostics"]
    assert diagnostics["llm_provider"] == "kimi-coding"
    assert diagnostics["deep_think_llm"] == "kimi-k2.6"
    assert diagnostics["quick_think_llm"] == "kimi-k2.6"
    assert diagnostics["backend_url"] == "https://api.kimi.com/coding"
    assert diagnostics["error_type"] == "RuntimeError"
    assert "APIConnectionError" in diagnostics["error_message"]
    assert diagnostics["last_progress_event"]["event_index"] == 5
    assert diagnostics["last_progress_event"]["tool_call_names"] == ["get_indicators"]
    assert diagnostics["partial_checkpoint"]["available"] is True
    assert debate["partial_checkpoint"]["last_progress_event"]["event_index"] == 5
