# TradingAgents 第 5 项｜A 股与 ETF 本地研究

从 Python 项目根目录运行。`--trade-date` 选定要研究的交易日，`--as-of` 指定可使用的本地数据截止时刻。指定过去的交易日、较晚的截止时刻是在今天复核过去，不代表当时已掌握所有回补数据。下面的时点对应本次复核；覆盖式回补可能使未来重跑时能查到的历史版本减少。

```bash
python -B -X utf8 scripts/research_local.py '生益科技财报、估值、公告与行业比较' --symbol 600183.SH --trade-date 20261216 --as-of '2026-12-17T10:04:19+08:00' --with-skills
python -B -X utf8 scripts/research_local.py '中韩半导体ETF折溢价' --symbol 513310.SH --trade-date 20261216 --as-of '2026-12-17T10:04:19+08:00'
```

使用其他标的时优先给完整交易所代码。`data` 是本地证据，`sources` 记录时间和来源，`limits` 列出不可用的条件。`calculations` 仅列实际执行的技能函数。`get_fundamentals` 提供股票及 ETF 研究结果；`get_income_statement`、`get_balance_sheet`、`get_cashflow` 保留独立调用；股票 `get_news` 返回指定日期范围的结构化披露。ETF 基本面分析师仅绑定基金资料工具。仍沿用任务隔离、私有输入导出限制和本地数据源约束。

## 财报与估值

- 按合并口径 `report_type=1` 选择利润、资产负债和现金流量表。要求报告期、披露日不晚于研究日，入库时间不晚于信息截止点。北交所财报使用代码归一视图。按实际披露日、更新标记和可见时间选版本；同优先级数字冲突时拒用该期。`statement_versions` 提供所选日期和更新标记。
- `financials` 分别给出营业收入、归母净利润、经营现金流的累计、单季及滚动十二个月值。单季为累计减上一季累计，一季度直接使用累计值；TTM 为本期累计＋上年全年−上年同期累计。上年基数非正不显示同比增速。`quality` 展示毛利率、经营现金流／合并净利润、资产负债率、流动比率和经营现金流减购建长期资产支出。比率为小数，`_pct` 为百分数。
- 估值以同日收盘与日估值表相符为前提。总市值从万元转换为元后除以 TTM 归母净利润，复核行情 PE。历史比较使用当前观察值之前至多 252 条估值记录。`--with-skills` 调用 `a-share-fundamental-valuation` 中的 `peg` 和 `cape`；PEG 使用历史累计同比，平滑 PE 用连续 3 至 5 个已披露年度的平均归母净利润，未经通胀调整。二者均不构成盈利预测或目标价。

## 公告和同业比较

- `announcements` 默认回看 365 天，按条件返回最近至多 30 条，列明来源、披露日、报告期和可见时间。范围限于定期报告、业绩预告、快报和分红进度。预告不替代正式业绩，方案不等于派息，未命中不等于没有公告。当前没有交易所全量公告全文及 ETF 公告库。
- `peers` 使用估值当日 `bak_basic.industry`，剔除自身。按证券代码消除重复；PE、PB 分别只纳入正值，分别列数量。有效样本不足 3 只时不报中位数和排名。分位＝（低于目标的数量＋并列数量的一半）÷ 有效数量。该行业口径可能比细分业务更宽，解读时应同时看盈利质量和资产结构。

## ETF

- `fund_profile` 在有可见记录时提供名称、基准、管理人和费率。仅当请求日、价格日和单位净值日一致，公告和入库已可见，且数据有效且无歧义时，计算 `premium_pct`＝（收盘价 ÷ 单位净值 − 1）× 100%。
- `premium_reference.last_matched` 单列最近可核验的配对；`prior_median_pct` 使用请求日前至多 20 个可配对的观测值，至少需要 3 个。参考值不能替代当日缺失的折溢价，也不是盘中 IOPV。净值修订、重复冲突或缺失需检查 `limits`。

## 复核

从 WSL 仓库根目录运行，使用项目虚拟环境和 Linux 本地临时目录。测试不需要模型授权。

```bash
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_equities.py tests/test_local_research.py tests/test_research_4b.py tests/test_alan_business_db_dataflow.py tests/test_options_analyst_integration.py
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python -B -m pytest -q -p no:cacheprovider
```
