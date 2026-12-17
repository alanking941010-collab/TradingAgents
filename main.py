from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.default_config import DEFAULT_CONFIG

from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# Create a custom config
config = DEFAULT_CONFIG.copy()
# Both slots inherit the finance policy.
config["max_debate_rounds"] = 1  # Increase debate rounds

# Configure data vendors (Alan local fork: read-only business SQLite DBs)
config["data_vendors"] = {
    "core_stock_apis": "alan_db",
    "technical_indicators": "alan_db",
    "fundamental_data": "alan_db",
    "news_data": "alan_db",
}

# Initialize with custom config
ta = TradingAgentsGraph(debug=True, config=config)

# forward propagate
_, decision = ta.propagate("NVDA", "2024-05-10")
print(decision)

# Memorize mistakes and reflect
# ta.reflect_and_remember(1000) # parameter is the position returns
