"""Phase 22M live graph connection retry and fallback model tests."""

from __future__ import annotations

from pathlib import Path


def _final_state(*, product: str = "CU", trade_date: str = "2026-05-08", decision: str = "fallback ok") -> dict:
    return {
        "company_of_interest": product,
        "trade_date": trade_date,
        "market_report": "市场分析师报告。",
        "investment_debate_state": {
            "history": "多空研究辩论。",
            "judge_decision": "研究经理结论。",
        },
        "trader_investment_plan": "交易员计划。",
        "risk_debate_state": {
            "history": "风险辩论。",
            "judge_decision": decision,
        },
        "final_trade_decision": decision,
        "messages": [],
    }


def test_live_debate_retries_retryable_connection_errors_before_succeeding(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    calls: list[str] = []

    def flaky_runner(*, pack: dict, config: dict, selected_analysts: list[str], checkpoint_dir=None):  # noqa: ARG001
        calls.append(config["llm_provider"])
        if len(calls) < 3:
            raise RuntimeError("APIConnectionError: Connection error.")
        return {
            "final_state": _final_state(product=pack["product"], trade_date=pack["trade_date"]),
            "decision": "processed:primary-ok",
        }

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={"llm_provider": "kimi-coding"},
        timeout_fallback=True,
        graph_runner=flaky_runner,
        checkpoint_dir=tmp_path,
        connection_retry_attempts=3,
        connection_retry_delay_seconds=0,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert calls == ["kimi-coding", "kimi-coding", "kimi-coding"]
    assert debate["status"] == "success"
    assert debate["processed_signal"] == "processed:primary-ok"
    assert debate["llm_fallback_used"] is False
    assert [attempt["attempt"] for attempt in debate["llm_retry_history"]] == [1, 2, 3]
    assert debate["llm_retry_history"][0]["error_type"] == "RuntimeError"
    assert "APIConnectionError" in debate["llm_retry_history"][0]["error_message"]


def test_live_debate_uses_fallback_model_after_primary_connection_retries_fail(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    observed_configs: list[tuple[str, str, str | None]] = []

    def fallback_runner(*, pack: dict, config: dict, selected_analysts: list[str], checkpoint_dir=None):  # noqa: ARG001
        observed_configs.append((config["llm_provider"], config["deep_think_llm"], config.get("backend_url")))
        if config["llm_provider"] == "kimi-coding":
            raise RuntimeError("APIConnectionError: Connection error.")
        return {
            "final_state": _final_state(
                product=pack["product"],
                trade_date=pack["trade_date"],
                decision="fallback provider decision",
            ),
            "decision": "processed:fallback-ok",
        }

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={
            "llm_provider": "kimi-coding",
            "deep_think_llm": "kimi-k2.6",
            "quick_think_llm": "kimi-k2.6",
        },
        fallback_config_overrides={
            "llm_provider": "openai",
            "deep_think_llm": "gpt-5.5",
            "quick_think_llm": "gpt-5.5",
            "backend_url": "https://code.newcli.com/codex/v1",
        },
        timeout_fallback=True,
        graph_runner=fallback_runner,
        checkpoint_dir=tmp_path,
        connection_retry_attempts=2,
        connection_retry_delay_seconds=0,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert observed_configs == [
        ("kimi-coding", "kimi-k2.6", None),
        ("kimi-coding", "kimi-k2.6", None),
        ("openai", "gpt-5.5", "https://code.newcli.com/codex/v1"),
    ]
    assert debate["status"] == "success"
    assert debate["final_decision"] == "fallback provider decision"
    assert debate["llm_fallback_used"] is True
    assert debate["llm_retry_history"][-1]["stage"] == "fallback"
    assert debate["llm_retry_history"][-1]["llm_provider"] == "openai"


def test_live_debate_retries_fallback_connection_errors_before_succeeding(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    observed_configs: list[str] = []
    fallback_calls = 0

    def flaky_fallback_runner(*, pack: dict, config: dict, selected_analysts: list[str], checkpoint_dir=None):  # noqa: ARG001
        nonlocal fallback_calls
        observed_configs.append(config["llm_provider"])
        if config["llm_provider"] == "kimi-coding":
            raise RuntimeError("APIConnectionError: Connection error.")
        fallback_calls += 1
        if fallback_calls == 1:
            raise RuntimeError("APIConnectionError: Connection error.")
        return {
            "final_state": _final_state(
                product=pack["product"],
                trade_date=pack["trade_date"],
                decision="fallback retry ok",
            ),
            "decision": "processed:fallback-retry-ok",
        }

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={"llm_provider": "kimi-coding"},
        fallback_config_overrides={"llm_provider": "foxcode", "deep_think_llm": "gpt-5.5", "quick_think_llm": "gpt-5.5"},
        timeout_fallback=True,
        graph_runner=flaky_fallback_runner,
        checkpoint_dir=tmp_path,
        connection_retry_attempts=2,
        connection_retry_delay_seconds=0,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert observed_configs == ["kimi-coding", "kimi-coding", "foxcode", "foxcode"]
    assert debate["status"] == "success"
    assert debate["final_decision"] == "fallback retry ok"
    assert debate["llm_fallback_used"] is True
    assert [entry["stage"] for entry in debate["llm_retry_history"]] == [
        "primary",
        "primary",
        "fallback",
        "fallback",
    ]
    assert debate["llm_retry_history"][-1]["success"] is True
    assert debate["llm_retry_history"][-1]["llm_provider"] == "foxcode"


def test_live_debate_failure_diagnostics_include_retry_and_fallback_history(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    def failing_runner(*, pack: dict, config: dict, selected_analysts: list[str], checkpoint_dir=None):  # noqa: ARG001
        raise RuntimeError("APIConnectionError: Connection error.")

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={"llm_provider": "kimi-coding"},
        fallback_config_overrides={"llm_provider": "openai", "deep_think_llm": "gpt-5.5", "quick_think_llm": "gpt-5.5"},
        timeout_fallback=True,
        graph_runner=failing_runner,
        checkpoint_dir=tmp_path,
        connection_retry_attempts=2,
        connection_retry_delay_seconds=0,
    )

    debate = provider({"product": "CU", "trade_date": "2026-05-08"})

    assert debate["status"] == "failed"
    diagnostics = debate["diagnostics"]
    assert diagnostics["retry_attempts"] == 4
    assert diagnostics["fallback_used"] is True
    assert [entry["stage"] for entry in diagnostics["retry_history"]] == [
        "primary",
        "primary",
        "fallback",
        "fallback",
    ]
    assert diagnostics["retry_history"][-1]["llm_provider"] == "openai"


def test_live_debate_connection_exhaustion_uses_deterministic_pack_fallback(tmp_path: Path):
    from tradingagents.options.agent_debate import build_live_agent_debate_provider

    def failing_runner(*, pack: dict, config: dict, selected_analysts: list[str], checkpoint_dir=None):  # noqa: ARG001
        raise RuntimeError("APIConnectionError: Connection error.")

    provider = build_live_agent_debate_provider(
        selected_analysts=["market"],
        config_overrides={"llm_provider": "kimi-coding"},
        fallback_config_overrides={"llm_provider": "foxcode", "deep_think_llm": "gpt-5.5", "quick_think_llm": "gpt-5.5"},
        timeout_fallback=True,
        graph_runner=failing_runner,
        checkpoint_dir=tmp_path,
        connection_retry_attempts=2,
        connection_retry_delay_seconds=0,
    )

    debate = provider(
        {
            "product": "CU",
            "trade_date": "2026-05-08",
            "summary": {
                "selected_strategy": "short_iron_condor",
                "selected_decision": "watch",
                "selected_score": 61.0,
                "execution_liquidity_grade": "weak",
                "worst_scenario_pnl_cash": -6780.0,
                "replay_final_pnl_cash": 0.0,
            },
        }
    )

    assert debate["status"] == "deterministic_fallback"
    assert debate["source"] == "tradingagents_graph_connection_failure_deterministic_fallback"
    assert "short_iron_condor" in debate["final_decision"]
    assert debate["llm_fallback_used"] is True
    assert len(debate["llm_retry_history"]) == 4
    assert debate["diagnostics"]["fallback_used"] is True
    rendered = "\n".join(section["content"] for section in debate["sections"])
    assert "APIConnectionError" in rendered
    assert "execution_liquidity_grade=weak" in rendered


def test_background_launcher_preserves_retry_and_fallback_flags(tmp_path: Path):
    from scripts.options_background_launcher import build_background_launch_plan

    plan = build_background_launch_plan(
        command=[
            ".venv/bin/python",
            "scripts/build_options_research_pack_daily.py",
            "--with-agent-debate",
            "--agent-connection-retry-attempts",
            "3",
            "--agent-fallback-preset",
            "main",
            "--agent-fallback-backend-url",
            "https://code.newcli.com/codex/v1",
        ],
        output_dir=tmp_path,
        run_name="fallback_launch",
        workdir=tmp_path,
    )

    assert "--agent-connection-retry-attempts" in plan["command"]
    assert "--agent-fallback-preset" in plan["command"]
    assert "--agent-fallback-backend-url" in plan["command"]
    assert "--stdout" in plan["command"]
    script = Path(plan["script_path"]).read_text(encoding="utf-8")
    assert "--agent-fallback-preset main" in script
    assert "--agent-fallback-backend-url https://code.newcli.com/codex/v1" in script


def test_single_and_daily_cli_parse_retry_and_default_kimi_fallback_preset():
    from scripts.build_option_research_pack import (
        _agent_debate_config_overrides as single_overrides,
    )
    from scripts.build_option_research_pack import (
        _agent_debate_fallback_config_overrides as single_fallback,
    )
    from scripts.build_option_research_pack import (
        build_arg_parser as build_single_parser,
    )
    from scripts.build_options_research_pack_daily import (
        _agent_debate_config_overrides as daily_overrides,
    )
    from scripts.build_options_research_pack_daily import (
        _agent_debate_fallback_config_overrides as daily_fallback,
    )
    from scripts.build_options_research_pack_daily import (
        build_arg_parser as build_daily_parser,
    )

    single_args = build_single_parser().parse_args([
        "CU",
        "--with-agent-debate",
        "--agent-connection-retry-attempts",
        "3",
        "--agent-connection-retry-delay-seconds",
        "0.5",
    ])
    daily_args = build_daily_parser().parse_args([
        "--trade-date",
        "2026-05-15",
        "--with-agent-debate",
        "--agent-connection-retry-attempts",
        "3",
        "--agent-connection-retry-delay-seconds",
        "0.5",
    ])

    assert daily_args.trade_date == "2026-05-15"
    assert single_args.agent_connection_retry_attempts == 3
    assert single_args.agent_connection_retry_delay_seconds == 0.5
    assert daily_args.agent_connection_retry_attempts == 3
    assert daily_args.agent_connection_retry_delay_seconds == 0.5
    assert single_overrides(single_args)["llm_provider"] == "foxcode"
    assert daily_overrides(daily_args)["llm_provider"] == "foxcode"
    assert single_overrides(single_args)["deep_think_llm"] == "gpt-5.5"
    assert single_overrides(single_args)["quick_think_llm"] == "gpt-5.5"
    assert daily_overrides(daily_args)["deep_think_llm"] == "gpt-5.5"
    assert daily_overrides(daily_args)["quick_think_llm"] == "gpt-5.5"
    assert single_overrides(single_args)["backend_url"] == "https://code.newcli.com/codex/v1"
    assert daily_overrides(daily_args)["backend_url"] == "https://code.newcli.com/codex/v1"
    assert single_fallback(single_args) == {
        "llm_provider": "kimi-coding",
        "deep_think_llm": "kimi-k2.6",
        "quick_think_llm": "kimi-k2.6",
        "backend_url": "https://api.kimi.com/coding",
    }
    assert daily_fallback(daily_args) == single_fallback(single_args)
    assert build_single_parser().parse_args(["CU", "--with-agent-debate"]).agent_fallback_preset == "kimi"
    assert build_daily_parser().parse_args(["--with-agent-debate"]).agent_fallback_preset == "kimi"
