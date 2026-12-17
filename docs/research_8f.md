# 8F｜本地研究入口、跨资产分析与实验复核

在 Python TradingAgents 仓库根目录运行。CLI、`research()` 和 `TradingAgentsGraph.research_local()` 使用同一路由。`--trade-date` 指估值日，`--as-of` 指北京时间资料截止点。晚于估值日的截止点只能用于事后复核。核对 `status`、`limits`、`sources` 和问题所需的实际字段；`OK` 不等于假设成立。

## 研究请求和证据

```bash
python -B -X utf8 scripts/research_local.py '600183.SH 股东持仓' --trade-date 20261216 --as-of 2026-12-17T21:27:27+08:00
python -B -X utf8 scripts/research_local.py 'CU2701 与 CU2702 价差' --trade-date 20261216 --as-of 2026-12-17T21:27:27+08:00
python -B -X utf8 scripts/research_local.py '铜价上涨10%，对生益科技、东山精密的成本和利润有何影响？' --trade-date 20261216 --as-of 2026-12-17T21:27:27+08:00
python -B -X utf8 scripts/research_local.py '美元走强、实际利率上升，黄金、白银、铜的风险敞口有什么差异？' --trade-date 20261216 --as-of 2026-12-17T21:27:27+08:00
```

- 股东持仓读可见的前十名股东，流通股东单列。显式日期区间与近 N 个交易日分别处理；代码和日期冲突时先消除歧义。名称识别受别名词典限制，优先用带市场后缀的代码。
- `calendar_spread` 按输入顺序取同日有成交的两条上市合约，第一条收盘减第二条。`joint_analysis` 对齐同合约期货收盘收益与股票收盘价相对前收盘价的收益。默认 60 对，至少 20 对，分半复核斜率方向。股价对铜价的历史敏感度不能直接推算成本、利润率或估值；需另核采购占比、套保和价格转嫁。净风险还需各腿头寸与乘数。
- 商品 `contrast` 并列价格、周库存、基差、曲线与反证；单日正基差不能证明升水正在扩大。查询铜价历史波动率走商品模块，加 IV 时再取期权。需要未来波动率时应另做独立检验。
- 组合主题冲击需显式本地 `--account`，匹配证券级 `security_themes`；未知权重分别按零、全部暴露给出边界。净资产损失比例须有已对平的同日权益。私人研究不导出给模型。

## 事前观点与反馈

`--experience-dir` 指向仓库外的本机目录，适用于公开的单只 A 股或 ETF。用 `--forecast-json` 指定含 `target`、`forecast_pct`、`thesis`、`falsifier` 的本地文件，目标日必须晚于登记日，预测口径为目标日开盘到收盘百分数。保留 `forecast_ref` 和原始研究证据。待目标日收盘且行情已入库，使用同标的、同目录及 `--settle-forecast <forecast_ref>` 登记复核。后续不同任务按截止点和标的复算可用结果，仅返结构化误差和方向，不共享私有文字。用 `--task` 隔离不同研究。`--state-dir` 的任务检查点另存，不能和经验导出混用。无当日行情则不评分。

## 固定的真实行情实验

假设：滞后八个交易日的五日累计收益可以改善生益科技下一交易日开盘至收盘收益的预测。每个决策日 16:00 检查输入是否已入库；训练标签日期和入库时间均须早于样本外首个决策日。2026-11-25 切分，标准化只拟合训练集，Ridge 系数惩罚 1。比较零收益与训练均值；对零基准分半和逐日剔除，任一失败即否决。实验为固定设计的离线 CPU 任务，无自动大模型选题、外部模型调用或交易收益声称。

Windows 用本机 Python 准备数据，Ubuntu WSL 使用现有 finance-labs 部署和只读挂载。选择一个全新的仓库外目录，准备命令写入其 input 子目录；每次运行在 Linux 下单独留档，已有结果目录不覆盖。示例中的绝对路径可自行替换。

```bash
python -B -X utf8 scripts/alpha8f_prepare.py E:/curious_twinkle/research/TradingAgents/phase8f_new/input
wsl.exe -d Ubuntu -- /usr/bin/python3 -B /mnt/e/cautious_twinkle/projects/TradingAgents/scripts/alpha8f_cpu.py /mnt/e/curious_twinkle/research/TradingAgents/phase8f_new
```

回传已有验收结果：

```bash
python -B -X utf8 scripts/research_local.py 600183.SH --trade-date 20261216 --as-of 2026-12-18T00:04:10+08:00 --alpha-evidence E:/curious_twinkle/research/TradingAgents/phase8f/result
```

`reviewed_experiment` 要求标的、时间、数据版本、预测和复算结果匹配。输入被覆盖时停止引用；保留归档不代表当前数据库还能重建原样本。结论仅适用于这个标的、观察期及固定设计。复核使用独立的十进制收益计算和标准化单变量岭回归解析式，未调用另一模型盲审。

```bash
.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_8f.py tests/test_local_research.py tests/test_research_8e.py tests/test_commodity_research.py tests/test_research_4b.py
.venv/bin/python -B -m pytest -q -p no:cacheprovider
```
