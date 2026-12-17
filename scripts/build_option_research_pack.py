#!/usr/bin/env python3
"""Build a unified SHFE option research pack and local artifacts.

The script is side-effect-free: it writes JSON/Markdown artifacts and can print
Markdown for downstream Hermes delivery, but it never sends a message or order.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.options_cli_common import resolve_output_dir  # noqa: E402
from tradingagents.options.agent_debate import (  # noqa: E402
    append_agent_debate_to_research_pack,
    build_live_agent_debate_provider,
    load_agent_debate_json,
)
from tradingagents.options.docx_report import write_docx_report  # noqa: E402
from tradingagents.options.research_pack import (  # noqa: E402
    build_option_research_pack,
    build_option_research_pack_hermes_cron_spec,
)


def _safe_part(value: Any) -> str:
    if value is None:
        return "latest"
    return "".join(ch for ch in str(value) if ch.isalnum() or ch in ("-", "_")) or "latest"


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build one side-effect-free SHFE option research pack with JSON, Markdown, and Feishu payload artifacts."
    )
    parser.add_argument("symbol", help="SHFE option product or alias, e.g. CU, copper, 铜, AU")
    parser.add_argument("--date", dest="trade_date", help="Trade date, e.g. 2026-05-01")
    parser.add_argument("--expiry", help="Optional maturity date, e.g. 20260625")
    parser.add_argument("--strategy-type", default=None, help="Optional explicit strategy override; omit for selector auto-pick")
    parser.add_argument("--directional-bias", default="neutral", help="Selector directional bias: bullish, bearish, neutral/range")
    parser.add_argument("--volatility-view", default=None, help="Volatility regime view, e.g. range_bound_high_iv, moderate_iv")
    parser.add_argument(
        "--review-date",
        dest="review_dates",
        action="append",
        default=None,
        help="Replay review date; repeat for multiple dates.",
    )
    parser.add_argument("--risk-budget-cash", type=float, default=None, help="Optional CNY risk budget")
    parser.add_argument(
        "--min-credit-pct-of-wing-width",
        type=float,
        default=None,
        help="Optional credit-quality filter for short iron condor",
    )
    parser.add_argument(
        "--max-bid-ask-spread-pct",
        type=float,
        default=None,
        help="Optional bid/ask quality filter",
    )
    parser.add_argument(
        "--constraint-mode",
        choices=["strict", "relaxed"],
        default="relaxed",
        help="Selector constraint handling. relaxed keeps liquidity/risk-budget failures as review candidates with warnings.",
    )
    parser.add_argument("--target", dest="delivery_target", default="feishu", help="Dry-run Feishu/Hermes target label")
    parser.add_argument("--cron-schedule", default="0 8 * * 1-5", help="Schedule used when printing a Hermes no-agent cron spec")
    parser.add_argument(
        "--agent-debate-json",
        default=None,
        help="Optional precomputed TradingAgents debate JSON to append to Markdown/DOCX without live LLM calls.",
    )
    parser.add_argument(
        "--with-agent-debate",
        action="store_true",
        help="Run the live TradingAgentsGraph and append analyst/debate/risk/portfolio sections. This can call LLMs.",
    )
    parser.add_argument(
        "--agent-llm-provider",
        default=None,
        help="Optional provider for --with-agent-debate, e.g. kimi-coding. Defaults to the shared finance model policy.",
    )
    parser.add_argument(
        "--agent-deep-model",
        default=None,
        help="Optional deep_think_llm model for --with-agent-debate.",
    )
    parser.add_argument(
        "--agent-quick-model",
        default=None,
        help="Optional quick_think_llm model for --with-agent-debate.",
    )
    parser.add_argument(
        "--agent-backend-url",
        default=None,
        help="Optional backend_url for --with-agent-debate provider routing.",
    )
    parser.add_argument(
        "--agent-analyst",
        dest="agent_analysts",
        action="append",
        default=None,
        choices=["market", "social", "news", "fundamentals"],
        help="Analyst to include in live --with-agent-debate; repeatable. Defaults to market/news/fundamentals.",
    )
    parser.add_argument(
        "--agent-debate-mode",
        choices=["graph-live", "graph-live-safe"],
        default="graph-live-safe",
        help="Live graph mode. graph-live-safe returns a timeout/failure debate so deterministic artifacts are still written.",
    )
    parser.add_argument(
        "--agent-debate-timeout-seconds",
        type=float,
        default=1800,
        help="Wall-clock timeout for --agent-debate-mode graph-live-safe.",
    )
    parser.add_argument(
        "--agent-finalization-grace-seconds",
        type=float,
        default=900,
        help=(
            "Extra bounded wait after timeout when all required live-graph sections "
            "are checkpointed, allowing graph finalization to return a true success."
        ),
    )
    parser.add_argument(
        "--agent-connection-retry-attempts",
        type=int,
        default=3,
        help="Retry retryable live-graph API connection errors this many primary-provider attempts before fallback.",
    )
    parser.add_argument(
        "--agent-connection-retry-delay-seconds",
        type=float,
        default=5,
        help="Delay between retryable live-graph API connection retries.",
    )
    parser.add_argument(
        "--agent-fallback-preset",
        choices=["shared", "none", "kimi", "main"],
        default="shared",
        help="Legacy graph-level retry preset. By default the shared router handles fallback per request.",
    )
    parser.add_argument("--agent-fallback-llm-provider", default=None, help="Optional fallback llm_provider after primary connection retries fail.")
    parser.add_argument("--agent-fallback-deep-model", default=None, help="Optional fallback deep_think_llm model.")
    parser.add_argument("--agent-fallback-quick-model", default=None, help="Optional fallback quick_think_llm model.")
    parser.add_argument("--agent-fallback-backend-url", default=None, help="Optional fallback backend_url; do not include API keys.")
    parser.add_argument("--output-dir", default=None, help="Artifact directory; defaults to TRADINGAGENTS_OPTIONS_RESEARCH_PACKS_OUTPUT_DIR or TRADINGAGENTS_OPTIONS_OUTPUT_ROOT/research_packs")
    parser.add_argument(
        "--stdout",
        choices=["summary-json", "markdown", "hermes-cron-spec", "none"],
        default="summary-json",
        help="Print JSON summary, research-pack Markdown, Hermes cron spec, or nothing. Files are always written.",
    )
    return parser


def _agent_debate_config_overrides(args: argparse.Namespace) -> dict:
    """Build TradingAgentsGraph config overrides for live agent debate."""
    if not any((args.agent_llm_provider, args.agent_deep_model, args.agent_quick_model, args.agent_backend_url)):
        from tradingagents.finance_policy import defaults
        return dict(defaults(),output_language="Chinese")
    overrides = {
        "output_language": "Chinese",
        "llm_provider": os.environ.get("TRADINGAGENTS_AGENT_LIVE_LLM_PROVIDER", "foxcode"),
        "deep_think_llm": os.environ.get("TRADINGAGENTS_AGENT_LIVE_DEEP_MODEL", "gpt-5.5"),
        "quick_think_llm": os.environ.get("TRADINGAGENTS_AGENT_LIVE_QUICK_MODEL", "gpt-5.5"),
        "backend_url": os.environ.get("TRADINGAGENTS_AGENT_LIVE_BACKEND_URL", "https://code.newcli.com/codex/v1"),
    }
    if args.agent_llm_provider:
        overrides["llm_provider"] = args.agent_llm_provider
        if args.agent_llm_provider == "kimi-coding":
            overrides["deep_think_llm"] = "kimi-k2.6"
            overrides["quick_think_llm"] = "kimi-k2.6"
            overrides["backend_url"] = "https://api.kimi.com/coding"
        elif args.agent_llm_provider == "foxcode":
            overrides["deep_think_llm"] = args.agent_deep_model or os.environ.get("TRADINGAGENTS_AGENT_LIVE_DEEP_MODEL", "gpt-5.5")
            overrides["quick_think_llm"] = args.agent_quick_model or os.environ.get("TRADINGAGENTS_AGENT_LIVE_QUICK_MODEL", "gpt-5.5")
            overrides["backend_url"] = args.agent_backend_url or os.environ.get("TRADINGAGENTS_AGENT_LIVE_BACKEND_URL", "https://code.newcli.com/codex/v1")
    if args.agent_deep_model:
        overrides["deep_think_llm"] = args.agent_deep_model
    if args.agent_quick_model:
        overrides["quick_think_llm"] = args.agent_quick_model
    if args.agent_backend_url:
        overrides["backend_url"] = args.agent_backend_url
    return overrides


def _agent_debate_fallback_config_overrides(args: argparse.Namespace) -> dict | None:
    """Build optional fallback config overrides without exposing secrets."""
    explicit = any(
        getattr(args, name) is not None
        for name in (
            "agent_fallback_llm_provider",
            "agent_fallback_deep_model",
            "agent_fallback_quick_model",
            "agent_fallback_backend_url",
        )
    )
    # Fallback is per request; do not rerun an entire graph on a stale provider.
    if args.agent_fallback_preset in ("shared", "none") and not explicit:
        return None

    if args.agent_fallback_preset == "main":
        overrides = {
            "llm_provider": os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_LLM_PROVIDER", "openai"),
            "deep_think_llm": os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_DEEP_MODEL", "gpt-5.5"),
            "quick_think_llm": os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_QUICK_MODEL", "gpt-5.5"),
        }
        env_backend = os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_BACKEND_URL")
        if env_backend:
            overrides["backend_url"] = env_backend
    else:
        overrides = {
            "llm_provider": os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_LLM_PROVIDER", "kimi-coding"),
            "deep_think_llm": os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_DEEP_MODEL", "kimi-k2.6"),
            "quick_think_llm": os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_QUICK_MODEL", "kimi-k2.6"),
        }
        env_backend = os.environ.get("TRADINGAGENTS_AGENT_FALLBACK_BACKEND_URL")
        if env_backend:
            overrides["backend_url"] = env_backend
        else:
            overrides["backend_url"] = "https://api.kimi.com/coding"

    if args.agent_fallback_llm_provider:
        overrides["llm_provider"] = args.agent_fallback_llm_provider
    if args.agent_fallback_deep_model:
        overrides["deep_think_llm"] = args.agent_fallback_deep_model
    if args.agent_fallback_quick_model:
        overrides["quick_think_llm"] = args.agent_fallback_quick_model
    if args.agent_fallback_backend_url:
        overrides["backend_url"] = args.agent_fallback_backend_url
    return overrides


def _artifact_paths(output_dir: Path, pack: dict[str, Any]) -> tuple[Path, Path, Path, Path]:
    stem = f"{_safe_part(pack['product'])}_{_safe_part(pack['trade_date'])}_{_safe_part(pack['selected_strategy'] if pack.get('selection_mode') == 'explicit_strategy_override' else pack.get('selection_mode'))}"
    return (
        output_dir / f"{stem}_research_pack.json",
        output_dir / f"{stem}_research_pack.md",
        output_dir / f"{stem}_research_pack.docx",
        output_dir / f"{stem}_feishu_payload.json",
    )


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    output_dir = resolve_output_dir(args.output_dir, kind="research_packs")
    output_dir.mkdir(parents=True, exist_ok=True)
    pack = build_option_research_pack(
        args.symbol,
        trade_date=args.trade_date,
        expiry=args.expiry,
        strategy_type=args.strategy_type,
        directional_bias=args.directional_bias,
        volatility_view=args.volatility_view,
        review_dates=args.review_dates,
        risk_budget_cash=args.risk_budget_cash,
        min_credit_pct_of_wing_width=args.min_credit_pct_of_wing_width,
        max_bid_ask_spread_pct=args.max_bid_ask_spread_pct,
        constraint_mode=args.constraint_mode,
        delivery_target=args.delivery_target,
    )
    if args.agent_debate_json and args.with_agent_debate:
        raise ValueError("Use either --agent-debate-json or --with-agent-debate, not both")
    if args.agent_debate_json:
        pack = append_agent_debate_to_research_pack(pack, load_agent_debate_json(args.agent_debate_json)(pack))
    elif args.with_agent_debate:
        pack = append_agent_debate_to_research_pack(
            pack,
            build_live_agent_debate_provider(
                selected_analysts=args.agent_analysts,
                config_overrides=_agent_debate_config_overrides(args),
                fallback_config_overrides=_agent_debate_fallback_config_overrides(args),
                timeout_seconds=(
                    args.agent_debate_timeout_seconds
                    if args.agent_debate_mode == "graph-live-safe"
                    else None
                ),
                timeout_fallback=args.agent_debate_mode == "graph-live-safe",
                finalization_grace_seconds=(
                    args.agent_finalization_grace_seconds
                    if args.agent_debate_mode == "graph-live-safe"
                    else None
                ),
                checkpoint_dir=output_dir / "agent_debate_checkpoints",
                connection_retry_attempts=args.agent_connection_retry_attempts,
                connection_retry_delay_seconds=args.agent_connection_retry_delay_seconds,
            )(pack),
        )

    pack_path, markdown_path, docx_path, payload_path = _artifact_paths(output_dir, pack)

    payload = pack["payloads"]["feishu_delivery_payload"]
    pack_path.write_text(json.dumps(pack, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    markdown_path.write_text(pack["markdown"], encoding="utf-8")
    write_docx_report(pack["markdown"], docx_path)
    payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    summary = {
        "product": pack["product"],
        "trade_date": pack["trade_date"],
        "expiry": pack.get("expiry"),
        "selection_mode": pack["selection_mode"],
        "selected_strategy": pack["selected_strategy"],
        "risk_budget_cash": pack["summary"].get("risk_budget_cash"),
        "constraint_mode": args.constraint_mode,
        "agent_debate_status": (pack.get("agent_debate") or {}).get("status"),
        "replay_max_drawdown_cash": pack["summary"].get("replay_max_drawdown_cash"),
        "replay_win_rate": pack["summary"].get("replay_win_rate"),
        "target": payload["target"],
        "dry_run": payload["dry_run"],
        "stdout_mode": args.stdout,
        "output_pack": str(pack_path),
        "output_markdown": str(markdown_path),
        "output_docx": str(docx_path),
        "output_payload": str(payload_path),
        "side_effect_free_note": "This script writes artifacts only; it does not send Feishu messages or orders.",
    }

    if args.stdout == "summary-json":
        print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    elif args.stdout == "markdown":
        print(pack["markdown"], end="")
    elif args.stdout == "hermes-cron-spec":
        spec = build_option_research_pack_hermes_cron_spec(
            args.symbol,
            trade_date=args.trade_date,
            expiry=args.expiry,
            strategy_type=args.strategy_type,
            directional_bias=args.directional_bias,
            volatility_view=args.volatility_view,
            review_dates=args.review_dates,
            risk_budget_cash=args.risk_budget_cash,
            min_credit_pct_of_wing_width=args.min_credit_pct_of_wing_width,
            max_bid_ask_spread_pct=args.max_bid_ask_spread_pct,
            constraint_mode=args.constraint_mode,
            target=args.delivery_target,
            schedule=args.cron_schedule,
            output_dir=str(output_dir),
        )
        spec["current_run_artifacts"] = {
            "output_pack": str(pack_path),
            "output_markdown": str(markdown_path),
            "output_docx": str(docx_path),
            "output_payload": str(payload_path),
        }
        print(json.dumps(spec, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
