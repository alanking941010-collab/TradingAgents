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

## 验证

```bash
.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_evidence_decisions.py tests/test_research_8f.py tests/test_finance_model_policy.py tests/test_research_4b.py
.venv/bin/python -B -m pytest -q -p no:cacheprovider
```
