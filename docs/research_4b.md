# TradingAgents 4B｜信用账户组合与研究任务隔离

本地 Python 入口 `scripts/research_local.py` 或 `TradingAgentsGraph.research_local()`。需要账户时显式传入 `--account`，不传则返回 `ACCOUNT_SNAPSHOT_REQUIRED`。账户、持仓、融资和笔记只在本机处理。账户研究返回数据、时间及限制，不产生交易指令。公开摘要、AlphaLab 快照和实时期权辩论拒收私有研究包。

## 使用示例

在仓库根目录执行。账户文件路径由环境变量 `ACCOUNT_JSON` 提供。`--trade-date` 是希望使用的收盘日，`--as-of` 是能使用的资料截止时刻（北京时间）。重估过去的仓位时要用实际取数截止时刻，不能把今天才回补的版本视作当时已知。

```bash
python -B -X utf8 scripts/research_local.py '我的持仓集中度和融资敞口' --account "$ACCOUNT_JSON" --as-of '2026-12-17T09:30:00+08:00' --trade-date 20261216
```

研究状态默认不落盘。若要保留笔记，在仓库外指定专用的本机私有目录 `PRIVATE_STATE`。例中的 `--note` 仅演示普通标签；不要把敏感信息写在命令行。再次执行时使用相同问题、日期、时点、账户版本及任务名称，并加 `--resume`。更换 `--task` 可对同一问题创建平行研究。

```bash
python -B -X utf8 scripts/research_local.py '我的组合敞口' --account "$ACCOUNT_JSON" --as-of '2026-12-17T09:30:00+08:00' --trade-date 20261216 --task baseline --state-dir "$PRIVATE_STATE" --note '核对分母'
python -B -X utf8 scripts/research_local.py '我的组合敞口' --account "$ACCOUNT_JSON" --as-of '2026-12-17T09:30:00+08:00' --trade-date 20261216 --task baseline --state-dir "$PRIVATE_STATE" --resume
```

## 账户输入和对账

支持原持仓记录的 `_cost_basis_asof`、`positions`、`_margin_split` 以及同日的 `_account_metrics_YYYYMMDD`，也接受下列结构化人民币快照。示例为虚构单位，实际输入应使用同一时点的券商数值。`balance` 描述仅有证券、现金与融资负债的简单账户；不要把其他资产负债塞进现金。缺少数据时省略字段，不能用零代替未知。

```json
{
  "snapshot_date": "2026-12-16",
  "known_at": "2026-12-16T20:00:00+08:00",
  "currency": "CNY",
  "positions": [
    {"code":"600001.SH","kind":"stock","qty":100,"financed":40,"own":60,"sector":"示例行业"},
    {"code":"513310.SH","kind":"etf","qty":250,"financed":0,"own":250,"sector":"示例基金"}
  ],
  "balance":{"date":"2026-12-16","market_value":1500,"cash":100,"financing_debt":600,"net_assets":1000}
}
```

- 当前范围：人民币股票和 ETF 正持仓。代码唯一，融资股数＋自有股数＝持仓数量。可见时间取本机文件修改时间与显式 `known_at` 的较晚者。包括账户日期或文件版本在内的未来输入会被拒绝。
- 只读查询 Tushare 同日股票、基金收盘价，要求入库时间不晚于截止时点。缺任一当日价格时列出缺口，不用部分持仓计算整个组合权重。`sources` 保留价格日和各字段可见时间。
- `snapshot_balance` 始终属于持仓快照日。净资产＝证券市值＋现金−融资负债；净负债＝融资负债−现金。若原记录只有总市值和净资产口径的合计仓位，则按「总市值 ÷ 合计仓位比例」估算净资产，净负债＝总市值−估算净资产，保留 `estimated_from_rounded_weights` 标记。现金和融资负债总额分别保持空值。`financed_share_mv` 是融资买入部分按行情计算的市值。
- `valuation` 属于行情日。不同日期只做固定数量重估，附 `FROZEN_QUANTITIES_NOT_CURRENT_HOLDINGS`，不沿用历史净资产、融资负债或杠杆。日报若采用同一持仓文件，市值核对只证明两条计价路径一致，无法证明期间没有交易。
- `weight_mv` 按证券总市值归一；`weight_nav` 按同日净资产计算，合计等于市值杠杆。净资产非正或缺失时不计算杠杆。行业和股票/ETF 拆分、前一及前三大持仓、HHI（市值权重平方和）、全体持仓同跌 1% 对应的静态损失均为表层敞口。没有基金成分和主题映射时不能推断 AI 硬件穿透比例。ETF 期权保护仍需期权链和对冲条件。

## 任务恢复与边界

问题、标的、模块、合约、业务日、截止时点、意图、任务标签和账户文件内容摘要参与生成任务编号。独立任务写入独立目录；恢复前重新取数，检查任务编号、完整证据和笔记摘要。账户版本、价格或检查点变化时拒绝错配；相同任务首次保存后不得无提示覆盖。`NEEDS_INPUT` 不保存可恢复状态。检查点为本地明文，校验用于发现错配和意外改动，不能替代文件访问权限。

`TradingAgentsGraph.propagate()` 的模型路径还按分析角色及模型配置隔离记忆、结果和 LangGraph SQLite 检查点。启用 `checkpoint_enabled` 时同一任务中断后从待执行节点继续，正常结束再清本任务检查点。不同任务的交易记忆不跨目录回读。实时期权研究包按输入与分析角色隔离，未标记的旧测试注入器保留调用方目录。直接访问底层存储或绕过入口调用原始图不在此契约内。

## 离线复核

在 WSL 项目根目录，使用项目虚拟环境及 Linux 本地临时目录。测试使用独立账户样例、行情副本和本地图，模拟中断、跨任务恢复、数据变更及隐私拒绝。完整回归包含这些测试。

```bash
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_4b.py tests/test_local_research.py tests/test_checkpoint_resume.py tests/test_memory_log.py tests/test_options_phase22f_live_graph_checkpointing.py
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -B -m pytest -q -p no:cacheprovider
```
