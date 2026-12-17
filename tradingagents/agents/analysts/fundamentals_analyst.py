from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from tradingagents.agents.utils.agent_utils import (
    build_instrument_context,
    get_balance_sheet,
    get_cashflow,
    get_fundamentals,
    get_income_statement,
    get_insider_transactions,
    get_language_instruction,
)
from tradingagents.agents.utils.options_integration import (
    augment_tools_for_options,
    options_analyst_instruction,
)
from tradingagents.dataflows.config import get_config


def create_fundamentals_analyst(llm):
    def fundamentals_analyst_node(state):
        current_date = state["trade_date"]
        instrument_context = build_instrument_context(state["company_of_interest"])

        tools = [
            get_fundamentals,
            get_balance_sheet,
            get_cashflow,
            get_income_statement,
        ]
        tools = augment_tools_for_options(
            tools,
            state["company_of_interest"],
            analyst_role="fundamentals",
        )

        system_message = (
            "You are a researcher tasked with analyzing fundamental information over the past week about a company. Please write a comprehensive report of the company's fundamental information such as financial documents, company profile, basic company financials, and company financial history to gain a full view of the company's fundamental information to inform traders. Make sure to include as much detail as possible. Provide specific, actionable insights with supporting evidence to help traders make informed decisions."
            + " Make sure to append a Markdown table at the end of the report to organize key points in the report, organized and easy to read."
            + " Use the available tools: `get_fundamentals` for comprehensive company analysis, `get_balance_sheet`, `get_cashflow`, and `get_income_statement` for specific financial statements."
            + options_analyst_instruction(state["company_of_interest"], "fundamentals")
            + get_language_instruction()
        )

        from tradingagents.local_research import active_request
        scope = active_request()
        if scope and 'commodity' in scope['modules']:
            tools = augment_tools_for_options([get_fundamentals], state["company_of_interest"], "fundamentals")
            system_message = (
                "Start with get_fundamentals. Separate reported physical balance, inventory, basis, futures curve, "
                "seat concentration and outright price trend. Cite dates, maturity and price basis. Report competing "
                "evidence and gaps without turning this evidence into an order. "
                + options_analyst_instruction(state["company_of_interest"], "fundamentals")
                + get_language_instruction()
            )
        elif scope and 'etf' in scope['modules']:
            tools = [get_fundamentals]
            system_message = (
                'Use get_fundamentals with the exact ETF symbol. Report the benchmark, management fee, '
                'requested trading day, price date, NAV date and release date. A null premium_pct means '
                'unavailable. Label last_matched by date and never mix two dates. Use lookthrough only for the disclosed period, report unexplained weight and distinguish closing premium from synchronous indicative bid/ask spreads. Do not use company statements.' + get_language_instruction()
            )
        elif scope and 'equity' in scope['modules']:
            system_message += (
                ' Start with get_fundamentals and the exact stock code. Distinguish YTD, single quarter and '
                'TTM, publication and information cutoff, cash conversion, positive-multiple peer counts '
                'and historical valuation. State missing inputs. Never imply a forward target from historical PEG.'
            )

        prompt = ChatPromptTemplate.from_messages(
            [
                (
                    "system",
                    "You are a helpful AI assistant, collaborating with other assistants."
                    " Use the provided tools to progress towards answering the question."
                    " If you are unable to fully answer, that's OK; another assistant with different tools"
                    " will help where you left off. Execute what you can to make progress."
                    " If you or any other assistant has the FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** or deliverable,"
                    " prefix your response with FINAL TRANSACTION PROPOSAL: **BUY/HOLD/SELL** so the team knows to stop."
                    " You have access to the following tools: {tool_names}.\n{system_message}"
                    "For your reference, the current date is {current_date}. {instrument_context}",
                ),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )

        prompt = prompt.partial(system_message=system_message)
        prompt = prompt.partial(tool_names=", ".join([tool.name for tool in tools]))
        prompt = prompt.partial(current_date=current_date)
        prompt = prompt.partial(instrument_context=instrument_context)

        chain = prompt | llm.bind_tools(tools)

        result = chain.invoke(state["messages"])

        report = ""

        if len(result.tool_calls) == 0:
            report = result.content

        return {
            "messages": [result],
            "fundamentals_report": report,
        }

    return fundamentals_analyst_node
