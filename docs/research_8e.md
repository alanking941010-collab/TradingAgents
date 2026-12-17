# TradingAgents 8E｜信用对账、组合穿透与商品风险因子

在仓库根目录执行。`--trade-date` 指估值日，`--as-of` 指资料可见截止点，均按北京时间。较晚截止点用于回看，不证明当时可交易。`ACCOUNT_JSON` 指本机单独保存的账户快照，不能放进仓库。账户查询只在本地执行，不把结果转成模型简报。

```bash
python -B -X utf8 scripts/research_local.py '我的信用账户对账、组合主题穿透及重复敞口' --account "$ACCOUNT_JSON" --trade-date 20261216 --as-of 2026-12-17T21:27:27+08:00
python -B -X utf8 scripts/research_local.py '铜供需与风险因子' --trade-date 20261216 --as-of 2026-12-17T21:27:27+08:00
```

## 信用账户

沿用 4B 的 positions、snapshot_date、known_at 和自有/融资数量拆分。在本地快照增加 `credit_statement`，`date` 与持仓日相同，`lines` 按完整证券代码索引，每项含券商 `qty` 与 `market_value`。金额用人民币元，最多两位小数。以下项目缺数据时留空，只有券商明确为零才填零。

- 总资产 `total_assets`＝证券市值 `market_value`＋现金 `cash`＋其他资产 `other_assets`。
- 总负债 `total_liabilities`＝融资本金 `financing_principal`＋未含在本金中的应计利息 `accrued_interest`＋其他负债 `other_liabilities`。同一费用只计一次。
- 净资产 `net_assets`＝总资产−总负债。若还保留旧 balance，日期及重叠字段须一致，financing_debt 对应融资本金。

查看 `data.credit_reconciliation`。逐证券比较数量与数量乘快照日收盘价的市值，金额按分四舍五入；明细差额为券商值减快照复算值，总额差额为计算值减报表值。RECONCILED 表示所需字段齐备且勾稽通过；INCOMPLETE 列出缺项；MISMATCH 列出差异。`applies_to_valuation` 仅同日且对账通过才为真。旧快照的估算净资产只作历史参考。余额未通过的完整报表不用于压力测算。资产负债覆盖倍数不等于券商维持担保比例。

## 底层证券与主题

`data.underlying_exposure` 的分母为证券总市值。直持加上各只 ETF 市值权重乘同一证券在该基金披露净资产中的占比；基金份额本身不再重复计入。按业务日、可见时间和披露批次选版，只穿透一层，非当日申赎篮子。

- `direct_and_fund` 为直接与间接共同持有的代码，`multiple_funds` 为多只基金共同持有的代码。`direct_fund_overlap` 为每只证券直持与间接权重取小后求和，不从组合总额中扣除。
- `identified_weight` 与 `unresolved_weight` 合计为 1。缺明细、缺分母、混批或覆盖超出 100% 的基金留作未识别。未解释权重不能直接当作现金。
- `industry` 为可见的行业参考，`allocated_themes` 按证券级 `security_themes` 或直持行 `theme_weights` 分配，单证券合计不超过 1。`overlapping_concepts` 使用估值日开盘啦概念标签；一个证券可属于多个主题，标签权重不能相加。未披露或市场错时会影响覆盖率。

## 商品

`physical_coverage` 逐品种说明供给、需求要核查的项目和已有证据。铜的精炼平衡、季调与保税调整来自同一 ICSG 批次，保留四舍五入残差。中国原铝估算值只作产量代理，月末距估值日超过 120 天提示过期。没有平衡表时保留缺口。上期所仓单按同日去重视图与可见时间校验分仓记录、单位及变动，晚到记录阻止整批汇总；周库存和仓单分开看。

`risk_factors` 针对同一上市交割月，取最多 91 个连续上期所交易日的收盘价。按相邻交易日两端都有数据的条件配对，最多 60 对，少于 20 对、零方差或最新宏观观测超过 10 天不估计。FRED 观测日期早于业务日、入库时间不晚于截止点。分别拟合带截距的一元回归，因变量为期货收盘收益率（百分数）。情景＝斜率×因子冲击：DFII10 美国十年期实际利率 +25bp，DTWEXBGS 广义美元指数 +1%，DEXCHUS 美元兑人民币 +1%，VIXCLS +5 点。中美收盘不同步，仅描述历史共变；各情景不可相加、不能直接推断因果。普通商品查询无需期权库。

## 复核命令（WSL 项目根目录）

```bash
.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_8e.py tests/test_research_4b.py tests/test_portfolio_risk.py tests/test_commodity_research.py tests/test_research_8d.py
.venv/bin/python -B -m pytest -q -p no:cacheprovider
```
