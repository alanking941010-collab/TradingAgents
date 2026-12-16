# TradingAgents × AlphaLab｜4A 只读数据接线和技能使用说明

研究入口是旧版 Python 仓库的 `scripts/research_local.py`。把问题、标的、业务日期和北京时间截止点交给它。它按意图选择资产与可选期权模块，输出带来源、时间和缺数说明的 JSON。新版官方 CLI 和 AlphaLab 只接收挑选后的输入，不需要数据库路径。

## 从问题到研究材料

| 使用位置 | 读取什么 | 已验收边界 |
|---|---|---|
| Python TradingAgents | `tradingagents.local_research.research` 读取本地库。旧图的 `propagate(..., question=...)` 返回研究包和空决策 | 问题入口不启动模型、不读取历史决策或检查点。保留旧双参数图调用，旧图仍可能调用模型；历史取数请用本地入口。|
| 新版 TradingAgents 1.0.3 | `--format ta-brief` 挑出市场数据、时点、来源、限制和已执行计算，不带原始自由文本 | 断网检查 CLI 发往本机的实际请求，收到摘要即拒绝请求；只验传参，不代表模型已读完或下了结论。|
| 大摩 AlphaLab | `--alpha-snapshot` 生成 `task.json`、`manifest.json`、`observations.csv` | 已验证官方配置加载和只读输入、日期、哈希、收益复算及篡改拒绝。只开放单只 A 股日频窗口，不自动提交训练、回测或模型评审。|

## 数据和时点

三库用 SQLite `mode=ro` 和 `PRAGMA query_only=ON`，连接在读取后关闭。路径默认相对 Windows `E:/star` 或 WSL `/mnt/e/star`。如需指定隔离副本，分别用 `TRADINGAGENTS_TUSHARE_DB`、`TRADINGAGENTS_METALS_DB` 和 `TRADINGAGENTS_SHFE_OPTIONS_DB`。不把整库挂进实验环境。

| 资产 | 本地表或视图 | 关键条件 |
|---|---|---|
| 股票 | Tushare 日线、`raw_daily_basic`、利润表、资产负债表、现金流量表 | 优先北京时间视图，合并报表按报告期、实际披露、更新标记、可见时间选取。估值不替代三表。|
| ETF | Tushare `raw_fund_daily`、`raw_fund_nav` | 价格日、净值日和请求业务日一致，且净值已公告、已入库才算 `(收盘价 / 单位净值 − 1) × 100%`。|
| 商品 | Tushare `raw_fut_mapping`、`raw_fut_daily`；metals `v_cst_shfe_weekly_stock` | 主力映射与价格日期相同，指定月份只取该合约。上期所周库存用 total 行，不拿仓单代替库存。库存变动方向要从数据核实。|
| 商品期权 | shfe_options `v_cst_iv_rv_spread`、`v_cst_option_daily`、`option_contracts` | 有效期限，交易日 / 252。ATM 附近逐腿检查期权收盘、期货收盘、交易日基准、成交量及加权 IV。错日、错月、混用结算或标的收盘不符时不输出可比价差。|

`--as-of` 为可见性上限，带时分秒时须写时区；裸日期代表北京时间当日 23:59:59。`--trade-date` 限制业务日期且不得晚于截止日。`known_at` 是当前保存版本的入库或计算时间，不等于首次发布日期。覆盖更新或回补可能使当时的版本无法再现。缺失或过晚的时间戳按不可用处理，旧日行情标 `PRIOR_DATE`。这只能保守重放现存版本，不能证明历史时点全部信息确实可用。

## 可直接执行的命令

在 Windows 旧版仓库根目录执行，使用能加载现有金融技能依赖的 Python。查询本身不需要模型密钥。

```bash
python -B -X utf8 scripts/research_local.py '铜库存下降，未来价格怎么看？' --as-of '2026-12-16T22:30:00+08:00' --with-skills
python -B -X utf8 scripts/research_local.py '铜当前 IV 是否偏贵？' --symbol CU2701.SHF --as-of '2026-12-16T22:30:00+08:00' --with-skills --format ta-brief
python -B -X utf8 scripts/research_local.py '生益科技目前估值是否合理？' --as-of '2026-12-16T22:30:00+08:00' --with-skills --alpha-snapshot ./stock_snapshot_new --window 60
python -B -X utf8 scripts/research_local.py '中韩半导体 ETF 当前溢价多少？' --as-of '2026-12-16T22:30:00+08:00'
```

导出目录必须不存在。明确标的优先使用带交易所后缀的完整代码；当前只做规则识别和少量别名映射，不是全市场名称识别。`OK` 表示所请求的基础字段可用，`LIMITED` 要逐项读 `limits`，`NEEDS_INPUT` 表示补输入前不能下判断。`skills` 是建议清单，`calculations` 才记录实际计算和脚本哈希。

## 技能怎么组合

| 技能 | 现阶段 | 使用边界 |
|---|---|---|
| `a-share-fundamental-valuation` | `--with-skills` 调用 `peg` | 以累计归母净利同比和市盈率做历史代理，不能当作前瞻增长率或公允价。|
| `commodity-crowding-analysis` | 调用 `pct_rank` | 同一合约持仓量样本分位，保留到期影响，不等于全市场拥挤度或净多仓方向。|
| `options-analytics-core` | 调用 `black76_price` 和 `implied_volatility` | 平值理论价反解自检，不是挂牌报价或对冲盈亏。后续策略研究应按开仓即 Delta 对冲、每日收盘再对冲复核成本与希腊值归因。|
| `alan_intelligence_engine`、`a-share-portfolio-review-pipeline` | 对应商品和 ETF/组合的研究方法 | 目前仅供路由选择；未自动启动情报、持仓或日报任务。|
| `investment-hypothesis-review`、`research-robustness-lab`、`independent-research-critic` | 可分别用于实验前写反证、实验中做稳健性、实验后独立复算 | 供 AlphaLab 后续研究编排；本轮未自动执行三阶段流程。回测需再逐行验证标签可得时点早于测试决策。|

## 六问实库验收｜北京时间 2026-12-16 22:30

| 问题 | 路由和结果 |
|---|---|
| 铜库存下降，未来价格怎么看？ | 商品。取得周库存、合约和持仓量分位；当次周报实际为增加，不能接受题设的“下降”。|
| 铜当前 IV 是否偏贵？ | 商品＋期权。可核验到 12 月 15 日 CU2701，6 条有效平值附近报价，完成加权 IV 核对和模型反解。不能据此判断 16 日的贵贱。|
| 生益科技估值是否合理？ | 股票。取得 600183.SH 三表、估值及历史增长代理；行情及估值限于 12 月 15 日。|
| 中韩半导体 ETF 当前溢价多少？ | ETF。没有 16 日同日价格和净值配对，`premium_pct=null`；未把上日参考值当作当日数据。|
| 持仓是否过度集中于 AI 硬件？ | 组合。`ACCOUNT_SNAPSHOT_REQUIRED`，不把缺少输入当成持有建议。|
| ETF 期权保护持仓是否划算？ | 组合＋期权。除账户快照外还需标的期权链及对冲条件；无仓位、无成本结论。|

前四例为 `LIMITED`，后两例为 `NEEDS_INPUT`。关闭期权库再跑，非期权模块仍可取数；显式 IV 请求缺链时不生成期权估算。验证的是数据、时点和路径，不包含投资判断。真实组合、融资和任务记忆隔离留给 4B。

## 复核交接

在 Ubuntu 的旧版仓库根目录运行以下命令，只检查给定公开市场输入。`~/finance-labs` 需保留已部署运行时和沙箱。若已修改快照，请重新导出，不要重写清单哈希。

```bash
cd /mnt/e/cautious_twinkle/projects/TradingAgents
CASE=/mnt/e/curious_twinkle/research/TradingAgents/phase4a/accept_20261217_010005
~/finance-labs/venv/bin/python -B scripts/check_research_handoff.py ta "$CASE/brief_2.txt"
~/finance-labs/venv/bin/python -B scripts/check_research_handoff.py ta "$CASE/brief_3.txt"
~/finance-labs/venv/bin/python -B scripts/check_research_handoff.py alpha "$CASE/snapshot"
```

AlphaLab 输入为 600183.SH 的 60 行日线。每日收益按 `close / pre_close − 1` 核对，不能把含回补的快照当作逐日历史版本库。旧版完整回归在 WSL 原生临时目录运行，子进程 PATH 以项目 `.venv/bin` 开头。原双参数图及无作用域底层函数保留兼容行为，不能将它们视为历史回放接口。
