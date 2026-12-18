# 上期所金属期权｜独立版本库与双口径 ATM IV

从 Python TradingAgents 仓库根目录运行。版本库位于 `E:/curious_twinkle/research/TradingAgents/iv_history/vintages.sqlite3`，Tushare 接口回执位于同目录 `source/`。两套生产库只读。历史补证和重建结果写入专用研究库，原来的已发布汇总保留。未指定 `--iv-archive` 的默认研究和证据审查仍执行原库校验。

## 复查指定标的月份

```bash
python -B -X utf8 scripts/research_local.py 'CU2701 IV' --trade-date 20261216 --as-of 2026-12-18T18:55:00+08:00 --iv-archive E:/curious_twinkle/research/TradingAgents/iv_history/vintages.sqlite3 --iv-mode review --iv-basis both
python -B -X utf8 scripts/shfe_iv_history.py --db E:/curious_twinkle/research/TradingAgents/iv_history/vintages.sqlite3 query CU2701 --day 20261216 --cutoff 2026-12-18T18:55:00+08:00 --mode review --basis both --details
```

使用明确交割月、交易日与北京时间资料截止点。`review` 取截至当时最新的已采集版本。`strict` 还将截止点限制在交易日当天；若策略在盘中决策，必须传真实决策时刻。历史补抓只在实际采集后可见，不代表能用于原日实盘或无前视回测。无可见版本时返回 `NO_VERSION_VISIBLE`。查询支持 `close`、`settle`、`both`，两套结果互不替补。

- `close` 同时使用期货和期权收盘价；`settle` 两者均用结算价。按各自期货价上下 3% 选择有成交的期权，因此两套入选合约不一定相同。Black-76 年利率 1.5%，T 为上期所实际开市日数÷252，按成交量加权，至少两条有效腿。到期、涨跌停排除继续生效。
- 检查 `archived_iv_close` 和 `archived_iv_settle` 的 `verified`、`reason_codes`、`version`、`known_at`。任一入选腿价格低于或等于折现内在价值、明细有冲突或反解失败时，该口径整组留空。结算 IV 用于估值研究，不冒充可成交的收盘 IV。版本查询只输出本地研究 JSON。
- 研究库按交易日、合约月和实际观察时刻追加压缩版本，保留旧汇总、成交明细、元数据、期货对照价、日历依据、复算结果和 SHA-256。重复输入不追加版本，采集批次仍有回执。读取时复核摘要与计算。数据库触发器拒绝更新、删除或同键替换。研究库只保存有成交期权或已发布汇总的合约日，未采集的既往版本无法恢复。

## 后续采集

原生 Windows 作业 `d75173071bbc` 每日北京时间 07:15 和 21:15 执行。检查最近 12 个交易日并衔接上次水位，周日早晨从 2022-05-05 开始复查全历史。正常输出仅落本地，失败通知飞书。仓库 `scripts/shfe_iv_vintage_capture.py` 对应宿主同名脚本，使用原生 Windows 单端写入；运行时不调用外部模型。此频率只保留采集时能看见的版本，不保证捕获两次采集之间的变动。

`fetch_iv_repairs.py` 仅用于显式从 Tushare 补抓本次原审计明细的历史资料。增量任务从业务库及已保存回执取数。暂停采集可使用 `hermes cron pause d75173071bbc`；取消查询参数即可回到原入口，无需回写生产库。独立验算底稿对应本次前两个批次，应以新输出目录复查，不覆盖旧底稿。
