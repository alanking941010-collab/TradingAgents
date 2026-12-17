# TradingAgents 8A、8B、8C｜定价、资料可见性与对冲回放

适用范围：本地 Python 项目，日频研究与离线核验。`--trade-date` 是行情日，`--as-of` 是北京时间信息截止点。所有示例均为研究计算，不连接交易柜台。

## 8A｜逐合约定价

- 期权按具体交割月配对同日上市期货。全链头部显示最近月，逐腿计算、曲面各到期和策略取自己的月份；跨期 Gamma flip 使用等比例平移假设。缺少对应期货、重复、冲突或日历不全时拒绝，不以主连或其他月份代替。
- Black-76 年化采用上期所实际开市日：不含估值日、含到期日，T＝剩余交易日 ÷ 252。情景中的天数也按交易日递减。估值是 Black-76 波动率口径，没有增加美式提前行权模型。Vega 的模型单位为波动率变动 1.00，折成每个波动率点需除以 100。到期和无法反解的报价保留缺值。
- 整链分析主要口径为期权收盘和标的收盘，结算回退需要配对。分析师的近行权价 ATM 与 `research_local.py` 所用 ±3% 带内成交量加权 ATM 是两个不同汇总；单腿 IV 单独核验。

## 8B｜历史数据和版本

- 按可见时间过滤本地保存版本。期权生产入口查逐日历史表、合约元数据及修订、同月期货和交易日历。显式请求某日默认精确匹配。仅在数据库中有可见记录时才能重现，不能由更新后的版本还原已经覆盖的原始版本。裸日期代表北京时间当日结束，严格回放另用逐日截止。
- 股票三表及参与 TTM 的各期披露上限跟随实际估值日；缺当日价格时，旧价格只用于带日期的参考，不运行当日估值技能。旧日商品/期权数据不得生成当日 IV−RV。研究包保留来源、资料时间和数据摘要指纹。交互 CLI 进入统一的研究图入口。
- AlphaLab 的 `--alpha-snapshot` 默认 `--alpha-purpose inspection`，只允许查看输入并复算。`--alpha-purpose point_in_time --decision-time 15:00:00` 要求行数、末日和逐行决策时间合格，未通过则拒绝导出。接收端复核日期、哈希和可见性。该项仅核实输入，不证明特征、标签切分、预测或成交有效。

```bash
python -B -X utf8 scripts/research_local.py '铜 IV' --trade-date 20261216 --as-of 2026-12-17T10:30:00+08:00 --with-skills
python -B -X utf8 scripts/research_local.py '铜期货波动率' --trade-date 20261216 --as-of 2026-12-17T10:30:00+08:00
python -B -X utf8 scripts/research_local.py '生益科技估值' --trade-date 20261216 --as-of 2026-12-17T10:30:00+08:00 --alpha-snapshot ./pit_new --alpha-purpose point_in_time --window 60
```

## 8C｜RV 与每日对冲账

- 同一上市月份连续 N＋1 个交易日的收盘产生 N 个对数收益，按样本标准差 × √252 年化。`contract_rv` 的 N 等于剩余交易日；不足两条收益、缺日或无成交时不硬补。`realized_volatility` 给出 5、20、60 日结果。`continuous_rv_diagnostic` 仅作主连对照；有可用完整数据时另列 `intraday_contract_rv` 单日 5 分钟总 RV 和连续部分。历史 RV 不等于未来 RV。
- 回放用入场日冻结的具体期权腿。`--lots` 是策略组合手数。按净 Delta 就近取整、开仓对冲，前一日对冲手数赚取当日标的变动；每日收盘再平衡，最后一日平仓。指定稀疏复核日期仍计算全部中间交易日。缺腿、到期、缺日或开平仓无成交直接拒绝。暂不模拟行权交割。
- `--basis auto` 在有可核验的临近收盘报价时间、同一时点的看涨看跌配对及一致远期时优先中间价；否则同月双收盘，最后才是双结算。仅有入库时间不够确认同步报价。示例采用收盘价，属于模型计价。费用和滑点是交易台参数假设，不是券商实际成交数据。
- 铜、铝、锌使用交易台的默认费率公式，其他品种需给 `--costs-json`。铜示例每边每手期权费用 5 元、滑点取 2 个最小跳动与权利金 0.5% 的较大者；期货费用 3 元、滑点 1 跳。所有腿及期货调仓均按乘数记账。用 `--cost-scale 0` 或 `2` 比较成本敏感性。
- `hedged_ledger.days` 保存每日期权损益、期货损益、手续费、滑点、对冲前后手数及剩余 Delta。归因为剩余 Delta、Gamma、Theta、Vega、Vanna、Volga、残差及费用；残差承接离散步长、高阶项等。现金损益按入场净 Vega 每波动率点绝对值转为 VP，接近零时不折算。`profitable_mark_fraction` 是一笔交易的盈利观察日占比，不能充当多笔交易胜率。

```bash
# 默认逐日 15:00 检查。若当前版本在当日不可见则拒绝。
python -B -X utf8 scripts/replay_hedged.py CU2701.SHF long_straddle 20261209 20261216 --expiry 20261225 --lots 10
# 固定较晚截止点的事后复算；不要当成当日可交易信号。
python -B -X utf8 scripts/replay_hedged.py CU2701.SHF long_straddle 20261209 20261216 --expiry 20261225 --lots 10 --as-of 2026-12-17T10:30:00+08:00
```

复核：在 WSL 仓库根目录使用项目 `.venv/bin/python -B -m pytest -p no:cacheprovider -q`，PATH 前置项目虚拟环境，临时目录用 WSL 原生文件系统。回放金额以 `summary.final_pnl_cash` 的对冲后扣费净额为准，`option_only_pnl_cash` 只供期权腿核对。
