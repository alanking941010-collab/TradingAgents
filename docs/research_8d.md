# TradingAgents 8D｜财报版本、公告原文与 ETF 穿透

在仓库根目录运行。`--trade-date` 限制业务日，`--as-of` 限制本地当时可见的资料。晚截止点对历史的复算只用于回看。生产库通过 SQLite 只读连接访问，研究命令不联网，也不需要账户或期权库。

## 股票与公告

```bash
python -B -X utf8 scripts/research_local.py 600183.SH --trade-date 20261216 --as-of 2026-12-17T15:44:45+08:00
```

`statement_trend.periods` 展示最多八个报告期。三表采用合并口径，选版以实际估值日为上限，并检查披露日、更新标记和本地入库时间。同优先级金额冲突时剔除该期。单季取本年累计减上季累计，第一季度直接用累计，缺上季不跨期相减。滚动四季为本期累计＋上年全年－上年同期。`quality` 比率为小数。`statement_versions` 记录入选版本；`statement_trend.revisions` 展示多个可见版本，只有金额发生变化才可称为数值修订。被数据库覆盖的旧版本无法重建。

公告单独采集，依赖 curl_cffi、PyMuPDF，扫描页识别另需 rapidocr_onnxruntime。使用仓库外的专用目录，单次上限 30 份。以下示例为 Windows 的 Git Bash；WSL 请将目录前缀换成 `/mnt/e/`。复查已存证样本时跳过采集命令；新抓取数据需将截止时间设在采集完成之后。

```bash
export TRADINGAGENTS_FILINGS=E:/curious_twinkle/research/TradingAgents/phase8d/all_filings
python -B -X utf8 scripts/archive_filings.py 600183.SH --start 2026-12-01 --end 2026-12-17 --out "$TRADINGAGENTS_FILINGS" --limit 10 --ocr-empty
python -B -X utf8 scripts/research_local.py 600183.SH --trade-date 20261217 --as-of 2026-12-17T15:44:45+08:00 --full-text
```

`announcements` 是结构化事件，`filings` 是本地 PDF 索引。公告代码、公告日、采集时刻都要匹配。读取时复核原件、逐页文本和元数据摘要，按 PDF 哈希去重。常规研究及 get_news 返回索引；本地 JSON 的 `--full-text` 另含逐页正文。`ocr_pages` 需核对原件，`empty_pages` 提示缺文字层。没有命中只能说明指定档案和时点没有可用原件。

## ETF 持仓及折溢价

```bash
python -B -X utf8 scripts/research_local.py 510300.SH --trade-date 20261216 --as-of 2026-12-17T15:44:45+08:00 --compare-etf 510310.SH
python -B -X utf8 scripts/research_local.py 513310.SH --trade-date 20261216 --as-of 2026-12-17T15:44:45+08:00
```

`lookthrough` 取业务日已公告且截止点已入库的最新报告期及该期最新披露批次。重复同值只记一次，市值冲突或混合采集时点拒算。权重＝披露市值÷同期净资产×100%，优先用 total_netasset，缺失时用 net_asset。无有效分母只展示金额。未解释部分可能包括未披露证券、现金和负债。`--compare-etf` 要求两只基金同报告期并有可比分母，按相同证券两项净资产权重的较小值求和。研究工具列前十项，本地 JSON 可核对全表。

`premium_pct`＝（同日收盘价÷同日单位净值−1）×100%。`known_by_close` 为假时不能当作收盘决策信号。缺净值时保留 `premium_analysis.reference_date` 指明的历史参考，跨市场基金另标境外交易时段和汇率时差。

可用 `--iopv-json` 传入本地 JSON，字段 symbol、quote_at、iopv_at、observed_at、bid、ask、iopv、source。时间格式 YYYY-MM-DDTHH:MM:SS+08:00。买一、卖一与 IOPV 须在当日交易时段内同秒记录，且不晚于采集时刻和资料截止时刻。两个价差仅为指示值，缺少同步数据返回空。成交深度、跨市场休市、汇率和申赎成本另核。

## 核验

```bash
.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_8d.py tests/test_research_equities.py tests/test_research_8.py
.venv/bin/python -B -m pytest -q -p no:cacheprovider
```

覆盖财报缺期及修订、公告提前引用和篡改、OCR 页码、ETF 持仓冲突、不同报告期、净值晚到、IOPV 时间错配及任务隔离。实库验证另用独立 SQL 及逐季加总复算。
