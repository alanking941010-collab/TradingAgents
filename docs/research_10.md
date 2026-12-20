# 第十项｜多资产中文报告与按需归档

使用安装了 `python-docx` 的本机 Python，从仓库根目录启动 `scripts/research_report.py`。按需调用，不注册定时任务，也不调用模型。每次创建独立目录，不覆盖上次输出。按需组合 `--item`，所有项目共用行情日和带时区的资料截止时刻。缺少输入、任务指纹不符、来源晚到或时点不同会阻断；个别指标不可用则在页内标注。

```bash
python -B -X utf8 scripts/research_report.py --item equity:600183.SH --item etf:513310.SH --item commodity:CU --item iv:CU2701 --trade-date 20261216 --as-of 2026-12-18T20:48:36+08:00 --iv-archive "$IV_DB" --out "$REPORTS"
```

- `equity` 与 `etf` 使用带交易所后缀的证券代码。股票估值与报告期累计数分列。折溢价只配对同日收盘价和单位净值；事后可见的净值不代表当时能够交易。
- `commodity:CU` 查看铜的期现、库存与供需；`commodity:AU` 和 `commodity:AU2701` 提供黄金普通商品快照（不含角色评审）。`iv` 单独指定交割月和研究版本库，按 review 读取纯收盘和纯结算两套数据。核验失败的口径不展示为有效 IV。
- 市场版显式追加 `--ov-script "$OV_NOTES"` 可调用本机受信任的 `ov_notes.py`，只写公开指标的 Markdown 到 `Research_Notes/TradingAgents/Reports/`，回读一致后保存 `archive.json`。原始快照和 Word 文件在本机。
- 组合需另起一次运行，不能选用云归档或混入公开报告。权重分母是证券市值。快照日与行情日不同只表示旧数量重估，不推断当前实仓与信用负债。

```bash
python -B -X utf8 scripts/research_report.py --item portfolio --account "$ACCOUNT_JSON" --trade-date 20261216 --as-of 2026-12-18T20:48:36+08:00 --out "$PRIVATE_REPORTS"
```

输出目录选在仓库外。`report.docx` 与 `report.md` 同源。用报告编号、任务编号及输入版本对照 `report.json` 和 `inputs.json`；`manifest.json` 给出文件摘要。可调用 `tradingagents.local_research.reporting.verify(directory)` 校验文件并从输入重算指标；本地摘要用于发现意外改动，不是数字签名。样本为本地数据复盘，不代表经过第九项实时多角色评审。验证命令：`.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_report.py`。

## 两种归档不可互换

`review_evidence.py --live`（指定月联合研究）单次解释输出 `locked/<reference>.json`。核对 `status`、`locked.facts`、`alerts`、`opinion` 与 `attempts`；`FACTS_ONLY`（退出码 2）只有程序事实，不得将失败草稿当作结论。只有 `--live --panel` 的 `decision` 记录且状态为 `REVIEWED` 可用于下面的 `review:` Word 入口。单模型记录须使用 `locked_review.verify(root, reference, packet)` 重放，不能更名混入报告。

## 沪铜公开评审 → 研究报告

WSL 直接读 Windows 的 WAL 文件可能遇到间歇 I/O 故障。对已批准的公开商品＋期权单标的研究，在 WSL 进程设置 `TRADINGAGENTS_NATIVE_REVIEW_PYTHON` 为受信任 Windows Python 的 WSL 绝对路径。由该解释器在 Windows 原生只读查询，WSL 验证任务和证据指纹；不与数据库路径覆盖、外部实验或经验包混用。普通入口不变。读库故障与同日收盘缺失分别报错，不以旧行情替代。用同时安装项目依赖和 python-docx 的 Python：

```bash
python scripts/review_evidence.py "$QUESTION" --symbol CU2701 --trade-date "$DAY" --as-of "$CUT" --iv-mode review --task "$TASK" --archive "$ROOT" --live --panel
python scripts/research_report.py --item review:CU2701 --trade-date "$DAY" --as-of "$CUT" --review-root "$ROOT" --review-ref "$REF" --review-question "$QUESTION" --review-task "$TASK" --out "$OUTPUT"
```

`REF` 取首条命令成功返回的 reference。生成报告不调用模型。报告先按原问题重取，核对截止、合约、任务、卡片版本、裁决摘要与全部角色引用，重放裁决。错误或缺失时拒绝出报。仅限本地公开研究，不能与私有组合、自动归档或其他项目混用。每页附证据编号，原始卡和逐角色意见见 inputs.json。单个月差反转、数据可见日和汇总波动率均不足以证明全曲线反转、官方发布日期和具体跳空时段。

## 黄金两题共用入口

在项目环境中设置 `ROOT`、`OUTPUT` 为仓库外独立目录，WSL 可设置 `TRADINGAGENTS_NATIVE_REVIEW_PYTHON` 指向受信任的原生解释器。原生辅助仅接收白名单单标的公开请求。`QUESTION` 在两题中分别设为“黄金 AU2701 宏观与方向：实际利率、美元和避险需求能解释多少金价变化？”和“黄金 AU2701 期权开仓即 Delta 对冲、每日收盘再平衡，同月 IV 与 RV、跨式损益如何？”，为每题使用独立 `TASK` 与归档根目录。

```bash
DAY=20261218
CUT=2026-12-19T07:15:31+08:00
.venv/bin/python -B scripts/review_evidence.py "$QUESTION" --symbol AU2701 --trade-date "$DAY" --as-of "$CUT" --iv-mode review --task "$TASK" --archive "$ROOT"
# 确认公开卡片后，上一条显式追加 --live --panel；仅取 REVIEWED 返回的 reference 作为 REF。
.venv/bin/python -B scripts/research_report.py --item review:AU2701 --trade-date "$DAY" --as-of "$CUT" --review-root "$ROOT" --review-ref "$REF" --review-question "$QUESTION" --review-task "$TASK" --out "$OUTPUT"
```

使用任务作用域选择黄金宏观或联合版；仅接受事后公开评审。生成时重读、比对同包、核对每个角色的可见引用、重放裁决、复算基差及对冲账本，校验文件清单。程序表格与定性观点摘录分开；未取得合格证据时显式留缺，锚定月未能核验则拒绝出具联合报告。不能合并其他报告、账户或云归档。旧稿只作审计，不替换验证失败的版本。
## 白银固定月双属性与期权复盘

`commodity:AG2701` 输出普通快照；`review:AG2701` 使用与黄金相同的独立评审重放参数。例：

```bash
.venv/bin/python -B scripts/research_report.py --item review:AG2701 --trade-date "$DAY" --as-of "$CUT" --review-root "$ROOT" --review-ref "$REF" --review-question "$QUESTION" --review-task "$TASK" --out "$OUTPUT"
```

宏观与联合任务不可共用引用；每项重读原卡、重放角色裁决，不启动新评审。要求同月三品种可比样本，未覆盖处不出拟合结论，联合版需锚定月的 IV 与 RV 配对。程序单列观察、回归结果、费用和买卖双方净额，缺项不补零。报告只作事后复盘。

## 沪铝｜同月成本情景与评审

`commodity:AL2701` 输出普通快照。`review:AL2701` 沿用黄金与白银相同的重放参数，绑定原始任务与证据包。仅把同月真实期货行情交给评审；报告将假设电费与可观测报价分开，缺同月 AO 时拒绝出成本表。社库与周库存、注册仓单不可相加，长江均价减期货与上海升贴水分开列示。无合格 IV 时不出联合报告。收盘和结算两套路径独立重算，期货每手 5 吨，10 手/腿、示例成本每手单边期权 15 元、期货 75 元仅供跨品种工程比较。缺少同步盘口，非可成交回测。

[银河证券 2023-09-21 电解铝行业深度报告，PDF 第 20 页](https://pdf.dfcfw.com/pdf/H3_AP202309231599720243_1.pdf) 给出参考单耗：氧化铝 1.93 吨、电力 13,500 千瓦时、预焙阳极 0.45 吨。电价 0.30 / 0.40 / 0.50 元每度为等距压力测试，不是行业价格、政策门槛或厂商账单。铝期货减氧化铝折算成本和假设电费的余额，尚需覆盖阳极、税费、物流、人工、折旧等。
