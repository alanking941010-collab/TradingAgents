# TradingAgents 第 7 项｜商品研究与可选期权

Python 本地入口负责取数和计算。`--trade-date` 是研究业务日，`--as-of` 是本地数据可见时点；后者晚于研究日时是在复核历史，不是当时可交易的回测快照。

```bash
python -B -X utf8 scripts/research_local.py "铜供需与方向" --trade-date 20261216 --as-of 2026-12-17T10:30:00+08:00 --with-skills
python -B -X utf8 scripts/research_local.py "铜 IV" --trade-date 20261216 --as-of 2026-12-17T10:30:00+08:00 --with-skills
```

- **供需和库存**：ICSG 只取确有覆盖且已可见的铜月报。同一发布批次的原始平衡、季调平衡、保税库存调整平衡并列；没有平衡表时不拿产量或库存充当需求。上期所周报仅取总库存行，保留日期和原始单位，不与仓单相加。
- **基差和曲线**：同日现货参考减上期所指定或主力合约的收盘价。现货是长江有色报价平均、上金所 Au99.99 或 Ag(T+D) 参考，报价时点可能不同，不等同官方升贴水。曲线按交割月排序，用有成交与持仓的期货收盘；近月减远月为正表示近月较贵。无同日现货的品种保留缺口，不用错日或另一品种填。
- **持仓和方向**：同月有成交收盘跨 1、5、20 个连续开市日比较，缺一段就不报对应窗口。持仓量不能识别净多空；完整前 20 多、空会员各自加总后，对同日同合约持仓量计算净额比例，是席位方向代理，包含套保。`--with-skills` 另给同合约持仓量历史分位。方向证据显示相互支持和冲突的观察，不生成交易指令。 图内行情工具同样固定一个交割合约，避免把换月价差送入技术指标。
- **期权叠加**：普通商品任务不打开 `SHFE_OPTIONS`，市场分析师保留行情工具，基本面分析师用商品证据而非公司三表。显式期权意图附加工具与 IV 分析；查不到期权库仍保留商品证据。IV 和期货收盘需同日同月，期权方差沿用交易日 / 252。IV 减历史 RV 不是对未来波动率的已实现溢价。

在 WSL 仓库根目录，用项目虚拟环境和 Linux 临时目录验收：

```bash
export PATH="$PWD/.venv/bin:$PATH"
.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_commodity_research.py tests/test_local_research.py tests/test_options_analyst_integration.py tests/test_alan_business_db_dataflow.py
.venv/bin/python -B -m pytest -q -p no:cacheprovider
```
