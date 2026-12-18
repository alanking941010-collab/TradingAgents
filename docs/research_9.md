# TradingAgents 第九项｜让每个角色使用可核对的研究证据

这是 Python 增强版的显式审查入口。只在本机生成证据预览时无需模型；明确添加 `--live` 后，才把筛选过的公开指标、研究范围和前序发言发给共享模型。普通 `research_local.py` 和原有 `propagate()` 调用不自动启动这项审查。私人持仓、账户、笔记及检查点不能传入模型审查。程序返回研究判断，不会下单。

## 如何使用

在 WSL 的 TradingAgents 根目录执行。`--archive` 选择仓库外的本地经验目录。Windows 的本地预览可用相应 Windows 路径与 Python 解释器。业务日与北京时间资料截止点分别指定。

```bash
ARCH=/mnt/e/curious_twinkle/research/TradingAgents/phase9/experience
LAB=/mnt/e/curious_twinkle/research/TradingAgents/phase8f/result
.venv/bin/python -B scripts/review_evidence.py '铜供需' --trade-date 20261216 --as-of 2026-12-18T10:13:00+08:00 --archive "$ARCH"
```

要启动多智能体审查，在确认预览的证据范围后追加 `--live`。要按需接入已有 AlphaLab 实验，增加 `--alpha-evidence "$LAB"`。默认严格检查原始数据版本，错误标的、复盘前截止点、原始数据被覆盖、指标或预测不符均拒绝。当前 AlphaLab 适配的是 8F 已定义的单股、固定期限实验，不会自行发起新训练。

以下是历史反证复现实例。使用预先核对过的归档摘要，不要在发现版本冲突后给任意新文件重新计算摘要来放行。只有被否决的历史实验可走这条路径。若原始行情版本已更新，本机仍可从保存的实验文件复算历史否决；当期市场数据仍按研究截止点读取。

```bash
.venv/bin/python -B scripts/review_evidence.py 600183.SH --trade-date 20261216 --as-of 2026-12-18T10:13:00+08:00 --archive "$ARCH" --alpha-evidence "$LAB" --archive-pin 833e2a721291ea12f85044909778e289341f1f65a6596576cbc982340355a9d3 --task accepted-public-study --live
```

Python 接口为 `TradingAgentsGraph.propagate(..., evidence_archive=目录, alpha_evidence=实验目录, archive_pin=可选摘要, experience_dir=可选历史目录)`。返回状态里的 `evidence_review` 记录完整过程，交易信号返回 `None`。`--experience-dir` 用于显式读取既有经验。给相同标的换 `--task` 并把资料截止点设在既有复核之后，查询“生益科技 AlphaLab 预测”才能检验反证复用；普通估值问题不沿用该预测否决。

## 怎样读结果

- 每张卡片有独立编号、来源、适用标的、观察期和可见时间。整包摘要绑定任务和数据版本。只传允许字段；不能核实的 IV 不作为有效波动率证据。价格和期货合约缺精确业务日时拒绝生成方向结论。
- 证据模式使用专门的受限角色节点，沿用原研究图的快慢模型和多空、交易、风控、投资经理的连线与轮次。四位分析师、多空研究员、研究经理、交易员、三位风险分析师及投资经理依次审查。每个角色要给出支持编号、限制编号、解释、可观察的反证和 0 至 100 的主观置信度。置信度不代表回测胜率。新闻或情绪资料缺失时须说明不足。
- `observation` 允许用于支持，`descriptive_only` 仅用于描述，`research_only` 为待验证研究结果，`veto` 为被否决的假设。后三类须列入约束。程序检查引用是否合法、反证是否遗漏、范围与时间是否匹配；文字解释仍需人工判断。
- `REVIEWED` 表示角色审查和规则检查完成。实验被否决时返回 `NO_SIGNAL`，只针对这次研究的信号。资料缺失或纯回顾时最终判断为 `ABSTAIN`。`FAILED` 表示核验或执行失败，仅作排错，不作为金融反证。两种记录都写入 `decision/<内容摘要>.json` 并读回；记录中包含各轮引用和模型名称。
- 历史反证只在满足标的、时间和预测研究范围时作为约束引用。过去的模型发言不作为新事实。历史观点的实际表现仍通过 8F 预测反馈入口重新评分。账户资料仅在原有本地流程中处理。

## 股票盈利与估值评审

- 单股财报评审保留最新单季、相邻上季、累计同比、利润增量拆分、估值历史及剔除本股的同行汇总。金额以元计，`_pct` 为百分数，`_pp` 为百分点。估值分位使用当日前最多 252 个交易日，正倍数、并列取中秩；同业是同日行业宽样本，不直接代表合理估值。扣非利润只在当时可见且可以从累计数拆出时展示。利润率项包括交叉项，不能据此认定涨价或产品升级。
- `cash_coverage` 使用同一合并范围、同一期间的近四季经营现金流与合并净利润，年末直接取年报，其他期间使用上年年报加本期累计减上年同期。缺项、错期或分母非正时不计算，`CASH_COVERAGE_UNAVAILABLE` 阻止方向性判断。`verified_cash_coverage` 由代码复算，角色如需提及该指标，应引用对应卡片并使用核验原句。检查覆盖常见现金流表述，并不验证所有自然语言推断。
- 显式单股估值问题提供 `sensitivity`。15、18、20 倍是压力测试参数；按当前市值反推年度归母要求、10% 股价回报所需的年度归母，以及仅同年三季报可推的四季度缺口。它们不是可引用的预测。已有滚动利润低于门槛时，应描述还需补足多少，不应把条件门槛说成即将跌破的已实现利润。
- `attempts` 记录同一次评审的角色、尝试序号、模型、耗时、可获得的用量和结果码。结构解析、字段、引用、约束或现金表述未通过时仅重试当前角色，每个角色最多三次。已接受角色不重放。传输异常不在此层重试；失败记录保持 `FAILED / ABSTAIN`，不得当作成功观点。`cash_basis` 是现金表述未通过核验，不能推断每一次都是算错分母。诊断不保存被拒绝的原文。

## 盈利方向、对话长度和基金口径

- 单股估值审查将 `verified_thresholds` 与结论一起存档。按原有 15/18/20 倍假设复核年度归母要求及 10% 股价回报门槛；`ttm_position` 从已实现滚动归母相对年度要求出发，`below` 表示未达到，`gap_cny` 为差额绝对值（元），不是四季度预测。仅同年三季报可计算四季度所需金额。
- 角色理由与反证中的常见中文滚动盈利、全年和四季度金额表述按单位、倍数和方向复核，错配按 `numeric_direction` 只重试当前角色。相等不是突破或跌破。此规则不覆盖所有自然语言、条件链和未来路径，不应替代人工复核。
- 所有角色保留相同公开证据、引用规则、限制和否决条件；前序发言仅传角色及立场、相关上游与多空方向的论据和反证，重复的同文内容只发送一次。完整发言仍在决定归档。比较优化时分别报告固定发言回放的字符数和真实完成轮全部尝试的 token 数；另列失败的调试轮，不能直接据此认定账单降幅。
- ETF 的 `premium_reference` 同时提供此前最多 20 个配对日的样本数量、至少 3 对才计算的中位数。必须核对 `period` 与行情日；旧配对不构成当日净值，事后净值不构成盘中套利证据。单只 ETF 的 `verified_premium` 由同日同标的收盘价与单位净值复算；高于净值为溢价，低于为折价。理由和反证中常见的折溢价方向错误会触发角色级重试。

## 验证

```bash
.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_review_numbers.py tests/test_review_quality.py tests/test_evidence_decisions.py tests/test_research_8f.py tests/test_finance_model_policy.py tests/test_research_4b.py
.venv/bin/python -B -m pytest -q -p no:cacheprovider
```
