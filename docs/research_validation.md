# 固定题三路评测与铝产业链、盘口补充

独立、按需、只读。三个入口不修改现有证据归档，不接账户、撮合或交易。源数据库与 IV 历史库不写。原始付费资料和模型输入不对外发布。测试 `.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_benchmark.py tests/test_direct_industry.py tests/test_execution_replay.py`。

## 配对评测

Windows 仓库根目录用 `python -B -X utf8 scripts/research_benchmark.py --out "$NEW"` 在新外部目录冻结规则、源摘要及 8 个公开包。只支持内置的铜金银铝 2701 合约，20261215 和 20261218，截止为 2026-12-19T07:15:31+08:00。查看输入后在 WSL 设置 `TRADINGAGENTS_NATIVE_REVIEW_PYTHON` 为同一受信 Windows Python 的 WSL 绝对路径，使用同一代码，`export PATH="$PWD/.venv/bin:$PATH"`，再执行 `.venv/bin/python -B scripts/research_benchmark.py --out "$WSL_NEW" --pin "$PIN" --live --jobs 4`。PIN 为预览打印的协议摘要。脚本须重新从允许的数据源取到相同版本才发送模型，不能从任意归档重放到模型。两个重复，AB C 与 C B A 顺序；输出 `cells/题号/重复编号/组别/result.json`。禁止覆写，开始新实验重新冻结，不对已见案例声称盲测。

A 用固定规则取方向和复算；B 用单模型结构化问卷；C 使用现有图的 12 角色节点、既有角色可见范围、程序观察和裁决，再以同一 B 问卷读出评审。两模型组的最终读出均看到完整原卡和原题；C 额外看到通过的发言。图内按标准 scope 和职责分发，不把用户文字注入每个角色。记录原始结构化回答、角色发言与尝试元数据，不保存模型隐藏推理或密钥。程序恒不下单；历史强制弃权不是预测成功，运行失败不是正确弃权。Token 以供应商回传为准。`score(answer, target)` 的 target 需从独立重算生成，不能用 A 输出代替；逐题保存允许与必引证据。NA 只在该月确实缺失且不引用其他卡时得分；失败全计未交付。默认比较所有预定答项；再列完整配对、纯主模型配对，不能静默删除重试和中止。

## 铝产业资料

`python -B -X utf8 scripts/research_supplement.py --sources "$SOURCES" --pin "$REGISTRY_SHA256" --day 2026-12-18 --as-of 2026-12-20T14:24:00+08:00 --out "$FRESH_OUT"`。读取一个与指定摘要相同的 `registry*.json`。`edb` 映射序列 ID 至 `obs_<ID>.json` 的原始字节 SHA-256；`catalog` 为精确目录元数据；观测文件含 query、observed、raw、可选 meta。Markdown 自身未回传 ID 时按目录、名称、频率、单位、来源匹配，标记 metadata_match_no_echoed_id，不能写成上游回传 ID 已核验。目录结束日滞后单列，日频缺失不前填。`disclosed` 为披露行：原文路径只取本目录文件名、文件摘要、来源 URL、主体、期间结束日、单位、指标、数值、页码、保守公布时点及本地记录时间；两时点均不得越过 as-of。用 UTC+8 全时间。月报期末与月均计价窗口分开，同主体同口径才核算毛利。行业估算价差和公布利润不一致时同时列示，不替换。全国网电/自备电企业每吨成本不是元/度。迟到的行业记录不能回填进旧题。

## 期权执行研究

Windows 运行 `python -B -X utf8 scripts/research_supplement.py --day 20261218 --as-of 2026-12-19T07:15:31+08:00 --dates 20261211 20261214 20261215 20261216 20261217 20261218 --contract CU2701 --contract AU2701 --contract AG2701 --contract AL2701 --out "$FRESH_OUT"`。日期列表必须连续覆盖开市日。每个锚定月和后续 3 个交割月独立核验；25Δ RR 是收盘 OTM 看涨 IV 减看跌 IV，在绝对 Delta 两侧插值，Delta 间距超过 0.20 留缺，非无套利曲面。总 RV 含跳空，连续部分不等于可兑现收益。Black-76 利率 1.5%、交易日/252，未计美式提前行权。收盘、结算标记独立，示例费用每手每边 15/75 元；固定首日收盘最近双腿有成交的跨式、每腿 10 手，入场即取整对冲、每日调整、最后清零，卖方成本另扣。两端有效性均核验；无有效 IV 不写零收益。按日首 Greeks 二阶归因，残差显式列示；净额除入场每波动率点 Vega 的绝对值。

另附 `--book file.json` 时仅允许一份合约。输入 keys: contract（如 AL2701）、expiry（YYYYMMDD）、selected_at（含时区，先于首决策）、strike、lots、side（买 +1 卖 −1）、option_fee、future_fee（元/手/边）、option_impact、future_impact（逆向价格单位）、sessions。每个 session 含 day、decision、C、P、F。每张报价含 code（如 AL2701C19600.SHF）、multiplier、exchange_time、received_time、bid、ask、bid_size、ask_size、volume（当时累计成交量，不能用日末值补盘中）。时刻须有时区。需有权使用的行情与真实时间、数量、匹配合约。14:59–15:00 收盘窗口，三腿同步差≤1秒，至决策陈旧度≤2秒，先交易所再接收再决策。双边有效，期权相对价差≤10%，期货≤0.2%，检查数量、点差、平价区间。买按 ask 加冲击、卖按 bid 减冲击，期权中价配平价远期只用于风险；按同步期货实际买卖侧计对冲成本。阈值为工程假设，非经验最优。快照 updated_at 是入库时间，不能作市场时刻。合规输入最多产生 QUOTE_PROXY，不保证成交。前瞻研究另需事件先后、交易延迟、撤单和成交回执验证，不允许由结果下单。
