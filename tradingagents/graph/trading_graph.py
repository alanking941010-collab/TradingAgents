# TradingAgents/graph/trading_graph.py

import logging
import os
from pathlib import Path
import json
from datetime import datetime, timedelta
from typing import Dict, Any, Tuple, List, Optional

import yfinance as yf

logger = logging.getLogger(__name__)

from langgraph.prebuilt import ToolNode

from tradingagents.llm_clients import create_llm_client

from tradingagents.agents import *
from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.agents.utils.memory import TradingMemoryLog
from tradingagents.dataflows.utils import safe_ticker_component
from tradingagents.agents.utils.agent_states import (
    AgentState,
    InvestDebateState,
    RiskDebateState,
)
from tradingagents.dataflows.config import set_config

# Import the new abstract tool methods from agent_utils
from tradingagents.agents.utils.agent_utils import (
    get_stock_data,
    get_indicators,
    get_fundamentals,
    get_balance_sheet,
    get_cashflow,
    get_income_statement,
    get_news,
    get_insider_transactions,
    get_global_news
)
from tradingagents.agents.utils.options_tools import (
    get_option_research_pack,
    get_option_strategy_selection,
    get_option_trade_context,
)

from .checkpointer import clear_checkpoint, get_checkpointer, thread_id
from .conditional_logic import ConditionalLogic
from .setup import GraphSetup
from .propagation import Propagator
from .reflection import Reflector
from .signal_processing import SignalProcessor


class TradingAgentsGraph:
    """Main class that orchestrates the trading agents framework."""

    def __init__(
        self,
        selected_analysts=["market", "social", "news", "fundamentals"],
        debug=False,
        config: Dict[str, Any] = None,
        callbacks: Optional[List] = None,
    ):
        """Initialize the trading agents graph and components.

        Args:
            selected_analysts: List of analyst types to include
            debug: Whether to run in debug mode
            config: Configuration dictionary. If None, uses default config
            callbacks: Optional list of callback handlers (e.g., for tracking LLM/tool stats)
        """
        self.research_analysts = tuple(selected_analysts)
        self.debug = debug
        self.config = config or DEFAULT_CONFIG
        self.callbacks = callbacks or []

        # Update the interface's config
        set_config(self.config)

        # Create necessary directories
        os.makedirs(self.config["data_cache_dir"], exist_ok=True)
        os.makedirs(self.config["results_dir"], exist_ok=True)

        # Initialize LLMs with provider-specific thinking configuration
        llm_kwargs = self._get_provider_kwargs()

        # Add callbacks to kwargs if provided (passed to LLM constructor)
        if self.callbacks:
            llm_kwargs["callbacks"] = self.callbacks

        deep_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["deep_think_llm"],
            base_url=self.config.get("backend_url"),
            **llm_kwargs,
        )
        quick_client = create_llm_client(
            provider=self.config["llm_provider"],
            model=self.config["quick_think_llm"],
            base_url=self.config.get("backend_url"),
            **llm_kwargs,
        )

        self.deep_thinking_llm = deep_client.get_llm()
        self.quick_thinking_llm = quick_client.get_llm()
        
        self.memory_log = TradingMemoryLog(self.config)

        # Create tool nodes
        self.tool_nodes = self._create_tool_nodes()

        # Initialize components
        self.conditional_logic = ConditionalLogic(
            max_debate_rounds=self.config["max_debate_rounds"],
            max_risk_discuss_rounds=self.config["max_risk_discuss_rounds"],
        )
        self.graph_setup = GraphSetup(
            self.quick_thinking_llm,
            self.deep_thinking_llm,
            self.tool_nodes,
            self.conditional_logic,
        )

        self.propagator = Propagator()
        self.reflector = Reflector(self.quick_thinking_llm)
        self.signal_processor = SignalProcessor(self.quick_thinking_llm)

        # State tracking
        self.curr_state = None
        self.ticker = None
        self.log_states_dict = {}  # date to full state dict

        # Set up the graph: keep the workflow for recompilation with a checkpointer.
        self.workflow = self.graph_setup.setup_graph(selected_analysts)
        self.graph = self.workflow.compile()
        self._checkpointer_ctx = None

    def _get_provider_kwargs(self) -> Dict[str, Any]:
        """Get provider-specific kwargs for LLM client creation."""
        kwargs = {}
        provider = self.config.get("llm_provider", "").lower()

        if provider == "google":
            thinking_level = self.config.get("google_thinking_level")
            if thinking_level:
                kwargs["thinking_level"] = thinking_level

        elif provider == "openai":
            reasoning_effort = self.config.get("openai_reasoning_effort")
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort

        elif provider == "anthropic":
            effort = self.config.get("anthropic_effort")
            if effort:
                kwargs["effort"] = effort

        return kwargs

    def _create_tool_nodes(self) -> Dict[str, ToolNode]:
        """Create tool nodes for different data sources using abstract methods."""
        return {
            "market": ToolNode(
                [
                    # Core stock data tools
                    get_stock_data,
                    # Technical indicators
                    get_indicators,
                    # Compact SHFE options analytics tools for live analyst graph.
                    # Heavy audit/report/scenario tools stay available as direct utilities but
                    # are intentionally not exposed here to reduce full-graph timeout risk.
                    get_option_trade_context,
                    get_option_strategy_selection,
                    get_option_research_pack,
                ]
            ),
            "social": ToolNode(
                [
                    # News tools for social media analysis
                    get_news,
                ]
            ),
            "news": ToolNode(
                [
                    # News and insider information
                    get_news,
                    get_global_news,
                    get_insider_transactions,
                    # Compact SHFE options context for event-risk interpretation
                    get_option_trade_context,
                ]
            ),
            "fundamentals": ToolNode(
                [
                    # Fundamental analysis tools
                    get_fundamentals,
                    get_balance_sheet,
                    get_cashflow,
                    get_income_statement,
                    # Compact SHFE options context for volatility-regime interpretation
                    get_option_trade_context,
                ]
            ),
        }

    def _fetch_returns(
        self, ticker: str, trade_date: str, holding_days: int = 5
    ) -> Tuple[Optional[float], Optional[float], Optional[int]]:
        """Fetch raw and alpha return for ticker over holding_days from trade_date.

        Returns (raw_return, alpha_return, actual_holding_days) or
        (None, None, None) if price data is unavailable (too recent, delisted,
        or network error).
        """
        try:
            start = datetime.strptime(trade_date, "%Y-%m-%d")
            end = start + timedelta(days=holding_days + 7)  # buffer for weekends/holidays
            end_str = end.strftime("%Y-%m-%d")

            stock = yf.Ticker(ticker).history(start=trade_date, end=end_str)
            spy = yf.Ticker("SPY").history(start=trade_date, end=end_str)

            if len(stock) < 2 or len(spy) < 2:
                return None, None, None

            actual_days = min(holding_days, len(stock) - 1, len(spy) - 1)
            raw = float(
                (stock["Close"].iloc[actual_days] - stock["Close"].iloc[0])
                / stock["Close"].iloc[0]
            )
            spy_ret = float(
                (spy["Close"].iloc[actual_days] - spy["Close"].iloc[0])
                / spy["Close"].iloc[0]
            )
            alpha = raw - spy_ret
            return raw, alpha, actual_days
        except Exception as e:
            logger.warning(
                "Could not resolve outcome for %s on %s (will retry next run): %s",
                ticker, trade_date, e,
            )
            return None, None, None

    def _resolve_pending_entries(self, ticker: str) -> None:
        """Resolve pending log entries for ticker at the start of a new run.

        Fetches returns for each same-ticker pending entry, generates reflections,
        then writes all updates in a single atomic batch write to avoid redundant I/O.
        Skips entries whose price data is not yet available (too recent or delisted).

        Trade-off: only same-ticker entries are resolved per run.  Entries for
        other tickers accumulate until that ticker is run again.
        """
        pending = [e for e in self.memory_log.get_pending_entries() if e["ticker"] == ticker]
        if not pending:
            return

        updates = []
        for entry in pending:
            raw, alpha, days = self._fetch_returns(ticker, entry["date"])
            if raw is None:
                continue  # price not available yet — try again next run
            reflection = self.reflector.reflect_on_final_decision(
                final_decision=entry.get("decision", ""),
                raw_return=raw,
                alpha_return=alpha,
            )
            updates.append({
                "ticker": ticker,
                "trade_date": entry["date"],
                "raw_return": raw,
                "alpha_return": alpha,
                "holding_days": days,
                "reflection": reflection,
            })

        if updates:
            self.memory_log.batch_update_with_outcomes(updates)

    @staticmethod
    def research_local(
        question,
        as_of,
        *,
        symbol=None,
        trade_date=None,
        intent="auto",
        account=None,
        task=None,
        state_dir=None,
        resume=False,
        note=None,iv_mode='auto',
    ):
        """Read-only local research. Private memory requires an explicit storage root."""
        from tradingagents.local_research import research
        from tradingagents.local_research.identity import persist

        if (resume or note is not None) and state_dir is None:
            raise ValueError("private state directory required")
        packet = research(
            question, as_of, symbol=symbol, trade_date=trade_date, intent=intent, account=account, task=task,iv_mode=iv_mode
        )
        if state_dir is not None and packet["status"] != "NEEDS_INPUT":
            return persist(packet, state_dir, resume=resume, note=note)
        return packet

    def propagate(
        self,
        company_name,
        trade_date,
        *,
        question=None,
        intent="auto",
        account=None,
        task=None,
        state_dir=None,
        resume=False,
        note=None,
        as_of=None,
        evidence_archive=None,
        alpha_evidence=None,
        archive_pin=None,
        experience_dir=None,iv_mode="auto",
    ):
        """Private data stays local. Evidence review needs a separate explicit opt-in."""
        if evidence_archive is not None:
            if any(x is not None for x in (account, state_dir, note)) or resume:
                raise ValueError('private data cannot enter a model review')
            from .evidence_graph import review
            item = review(self, question or '', as_of or trade_date, archive=evidence_archive,
                          trade_date=trade_date, symbol=company_name, intent=intent, task=task,
                          alpha=alpha_evidence, archive_pin=archive_pin, experience=experience_dir,iv_mode=iv_mode)
            return {'evidence_review': item, 'final_trade_decision':item['decision']['final_trade_decision']}, None
        if any(x is not None for x in (alpha_evidence,archive_pin,experience_dir)):
            raise ValueError('explicit evidence archive required')
        from copy import copy
        from tradingagents.local_research import route, using_request
        from tradingagents.local_research.identity import scoped_config

        if question is not None or account is not None or state_dir is not None or resume or note is not None:
            packet = self.research_local(
                question or "",
                as_of or trade_date,
                trade_date=trade_date if as_of else None,
                symbol=company_name,
                intent=intent,
                account=account,
                task=task,
                state_dir=state_dir,
                resume=resume,
                note=note,iv_mode=iv_mode,
            )
            return {"research": packet, "final_trade_decision": "LOCAL_RESEARCH_ONLY"}, None
        try:
            request = route("", as_of or trade_date, trade_date=trade_date if as_of else None, symbol=company_name, intent=intent, task=task,iv_mode=iv_mode)
        except ValueError:
            if as_of is not None or intent != "auto":
                raise
            request = route("", trade_date, task=task)
            from tradingagents.local_research.identity import identify

            request["symbol"] = str(company_name).upper()
            request["task_id"] = identify(request)
        if "portfolio" in request["modules"]:
            return {
                "research": self.research_local(
                    "", trade_date, symbol=company_name, intent=intent, task=task
                ),
                "final_trade_decision": "LOCAL_RESEARCH_ONLY",
            }, None
        # An invocation owns its compiled saver and log; no mutation of shared config.
        worker = self
        if self.config.get("memory_log_path") or self.config.get("data_cache_dir"):
            from tradingagents.local_research.identity import digest, encoded

            # Different graph definitions cannot share an interrupted invocation.
            profile = [
                self.config.get(k)
                for k in (
                    "llm_provider",
                    "quick_think_llm",
                    "deep_think_llm",
                    "max_debate_rounds",
                    "max_risk_discuss_rounds",
                    "output_language",
                )
            ]
            request["task_id"] = digest(
                encoded([request["task_id"], getattr(self, "research_analysts", ()), profile])
            )
            worker = copy(self)
            worker.config = scoped_config(self.config, request["task_id"])
            worker.memory_log = TradingMemoryLog(worker.config)
            worker.log_states_dict = {}
            worker._checkpointer_ctx = None
            worker.curr_state = None
        with using_request(request):
            result = TradingAgentsGraph._propagate_scoped(worker, company_name, trade_date)
        if worker is not self:
            self.last_task_id = request["task_id"]
            self.curr_state = worker.curr_state
            self.ticker = worker.ticker
            self.log_states_dict = worker.log_states_dict
        return result

    def _propagate_scoped(self, company_name, trade_date):
        """Run the trading agents graph for a company on a specific date.

        When ``checkpoint_enabled`` is set in config, the graph is recompiled
        with a per-ticker SqliteSaver so a crashed run can resume from the last
        successful node on a subsequent invocation with the same ticker+date.
        """
        self.ticker = company_name

        # A dated task may not fetch later outcomes when replayed.
        if not self.config.get("memory_log_path"):
            self._resolve_pending_entries(company_name)

        if not self.config.get("checkpoint_enabled"):
            return self._run_graph(company_name, trade_date)
        cache = self.config["data_cache_dir"]
        with get_checkpointer(cache, company_name) as saver:
            original = self.graph
            try:
                self.graph = self.workflow.compile(checkpointer=saver)
                return self._run_graph(company_name, trade_date)
            finally:
                self.graph = original

    def _run_graph(self, company_name, trade_date):
        """Execute the graph and write the resulting state to disk and memory log."""
        # Initialize state — inject memory log context for PM.
        past_context = self.memory_log.get_past_context(company_name)
        init_agent_state = self.propagator.create_initial_state(
            company_name, trade_date, past_context=past_context
        )
        args = self.propagator.get_graph_args()

        # Inject thread_id so same ticker+date resumes, different date starts fresh.
        if self.config.get("checkpoint_enabled"):
            tid = thread_id(company_name, str(trade_date))
            args.setdefault("config", {}).setdefault("configurable", {})["thread_id"] = tid

        state = None
        if self.config.get("checkpoint_enabled"):
            state = self.graph.get_state(args["config"])
            if state.next:
                init_agent_state = None  # continue pending nodes, not a new input
            elif state.values and state.values.get("final_trade_decision"):
                init_agent_state = None
        if self.debug and init_agent_state is not None:
            trace = []
            for chunk in self.graph.stream(init_agent_state, **args):
                if len(chunk["messages"]) == 0:
                    pass
                else:
                    chunk["messages"][-1].pretty_print()
                    trace.append(chunk)
            final_state = trace[-1]
        else:
            if state is not None and init_agent_state is None and not state.next:
                final_state = state.values
            else:
                final_state = self.graph.invoke(init_agent_state, **args)

        # Store current state for reflection.
        self.curr_state = final_state

        # Log state to disk.
        self._log_state(trade_date, final_state)

        # Store decision for deferred reflection on the next same-ticker run.
        self.memory_log.store_decision(
            ticker=company_name,
            trade_date=trade_date,
            final_trade_decision=final_state["final_trade_decision"],
        )

        # Clear checkpoint on successful completion to avoid stale state.
        if self.config.get("checkpoint_enabled"):
            clear_checkpoint(self.config["data_cache_dir"], company_name, str(trade_date))

        return final_state, self.process_signal(final_state["final_trade_decision"])

    def _log_state(self, trade_date, final_state):
        """Log the final state to a JSON file."""
        self.log_states_dict[str(trade_date)] = {
            "company_of_interest": final_state["company_of_interest"],
            "trade_date": final_state["trade_date"],
            "market_report": final_state["market_report"],
            "sentiment_report": final_state["sentiment_report"],
            "news_report": final_state["news_report"],
            "fundamentals_report": final_state["fundamentals_report"],
            "investment_debate_state": {
                "bull_history": final_state["investment_debate_state"]["bull_history"],
                "bear_history": final_state["investment_debate_state"]["bear_history"],
                "history": final_state["investment_debate_state"]["history"],
                "current_response": final_state["investment_debate_state"][
                    "current_response"
                ],
                "judge_decision": final_state["investment_debate_state"][
                    "judge_decision"
                ],
            },
            "trader_investment_decision": final_state["trader_investment_plan"],
            "risk_debate_state": {
                "aggressive_history": final_state["risk_debate_state"]["aggressive_history"],
                "conservative_history": final_state["risk_debate_state"]["conservative_history"],
                "neutral_history": final_state["risk_debate_state"]["neutral_history"],
                "history": final_state["risk_debate_state"]["history"],
                "judge_decision": final_state["risk_debate_state"]["judge_decision"],
            },
            "investment_plan": final_state["investment_plan"],
            "final_trade_decision": final_state["final_trade_decision"],
        }

        # Save to file. Reject ticker values that would escape the
        # results directory when joined as a path component.
        safe_ticker = safe_ticker_component(self.ticker)
        directory = Path(self.config["results_dir"]) / safe_ticker / "TradingAgentsStrategy_logs"
        directory.mkdir(parents=True, exist_ok=True)

        log_path = directory / f"full_states_log_{trade_date}.json"
        with open(log_path, "w", encoding="utf-8") as f:
            json.dump(self.log_states_dict[str(trade_date)], f, indent=4)

    def process_signal(self, full_signal):
        """Process a signal to extract the core decision."""
        return self.signal_processor.process_signal(full_signal)
