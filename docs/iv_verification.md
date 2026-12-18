# 上期所金属 ATM IV：研究复算与历史时点

## 入口与时间

`research()`、`route()`、`TradingAgentsGraph.research_local()`、证据审查和联合研究使用 `iv_mode`。命令行 `--iv-mode auto|review|strict`。时刻均为北京时间，业务日不做时区换算。

- `auto`：资料截止日在估值日之后，进入 `review`；同日进入 `strict`。明确含回测意图的期权请求走严格模式。回测时显式传入当时的决策时刻。
- `review`：汇总、明细、期货、合约元数据、修订、日历均不得晚于资料截止点。允许明细晚于原汇总刷新，但要求按现存收盘数据逐腿重算并匹配原汇总。标为 `retrospective`，不能当作当日信号。
- `strict`：截止点不晚于业务日 23:59:59；盘中请求使用更早的指定时刻。逐腿记录及合约版本还要能追溯到原汇总计算时点，缺证据即拒绝。日终截止只用于核验版本覆盖，不代表收盘时能交易。原逐日对冲回放的执行逻辑保持不变。

```bash
python -B -X utf8 scripts/research_local.py '铜 IV' --trade-date 20261216 --as-of 2026-12-18T10:13:00+08:00 --iv-mode review
python -B -X utf8 scripts/research_local.py '铜 IV' --trade-date 20261216 --as-of 2026-12-16T15:00:00+08:00 --iv-mode strict
python -B -X utf8 scripts/review_evidence.py '铜 IV' --trade-date 20261216 --as-of 2026-12-18T10:13:00+08:00 --iv-mode review --archive ./../iv_preview
```

## 定价和拦截

同日、同一交割月期货与期权双收盘价。执行价距期货收盘不超过 3%，有成交，至少两条有效明细。Black-76，固定年利率 1.5%，剩余上期所开市日÷252，不含估值日、含到期日。逐张核对期权代码、行权价、认购认沽、到期日、来源版本、价格回代、明细 IV；加权按 Σ(IV × 成交量) ÷ Σ成交量。与原汇总核对腿数、总量与加权结果，额外与 Tushare 同月期货收盘交叉比对。严格禁止用结算价或主连代替。

`iv_checked_at` 记录程序运行时间，不参与可见性证明。`data.volatility.verification` 保存模式、截止、原汇总生成时间、校验和失败原因；`known_at` 指实际输入可见时点。仅校验通过的 IV 可用于匹配同合约历史 RV、工具和证据。若 RV 缺失，单独标记。回顾价差不能证明预期波动率收益。

主要原因：`IV_VERSION_UNAVAILABLE` 或 `IV_SUMMARY_NOT_VISIBLE_AT_CUTOFF` 表示版本时点不足；`IV_PRICE_BASIS_MISMATCH` 表示期权腿不是统一收盘价；`IV_TERM_MISMATCH`、`IV_TIME_BASIS_MISMATCH`、`IV_EXPIRY_MISMATCH`、`IV_CALENDAR_INCOMPLETE` 对应天数、口径、到期日、日历；`IV_CONTRACT_MISMATCH` 与 `FORWARD_CLOSE_MISMATCH` 检查同月合约与标的价；`IV_LEG_COUNT_MISMATCH`、`IV_VOLUME_MISMATCH`、`IV_WEIGHTED_MISMATCH` 分别表示张数、总成交量或加权 IV 不一致。`IV_EXCLUDED` 保留到期日、涨跌停等排除规则。

## 重跑全量审计

使用全新的仓库外目录，截止点选择已发生的时刻。生产库只读。每行的唯一键为交易日、品种和标的交割月，`reason` 为首个阻断原因，`reasons` 为全部已识别原因。源表并非逐月发布 ATM；未发布的合约月只做覆盖统计。`old_pass` 表示将旧校验规则重新用于本次所见的版本，不能解释为历史每日实际成功次数。`strict_pass` 对应当天日终，不代表重建已覆盖的历史原件。

```bash
python -B -X utf8 scripts/audit_shfe_iv.py --out ../iv_audit_new --as-of 2026-12-18T17:13:00+08:00
.venv/bin/python -B -m pytest -q tests/test_iv_verification.py tests/test_local_research.py tests/test_research_8.py tests/test_evidence_decisions.py tests/test_commodity_research.py
.venv/bin/python -B -m pytest -q
```
