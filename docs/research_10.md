# 第十项｜多资产中文报告与按需归档

使用安装了 `python-docx` 的本机 Python，从仓库根目录启动 `scripts/research_report.py`。按需调用，不注册定时任务，也不调用模型。每次创建独立目录，不覆盖上次输出。按需组合 `--item`，所有项目共用行情日和带时区的资料截止时刻。缺少输入、任务指纹不符、来源晚到或时点不同会阻断；个别指标不可用则在页内标注。

```bash
python -B -X utf8 scripts/research_report.py --item equity:600183.SH --item etf:513310.SH --item commodity:CU --item iv:CU2701 --trade-date 20261216 --as-of 2026-12-18T20:48:36+08:00 --iv-archive "$IV_DB" --out "$REPORTS"
```

- `equity` 与 `etf` 使用带交易所后缀的证券代码。股票估值与报告期累计数分列。折溢价只配对同日收盘价和单位净值；事后可见的净值不代表当时能够交易。
- 首个商品模板为 `commodity:CU`，只看铜的期现、库存与供需。`iv` 单独指定交割月和研究版本库，按 review 读取纯收盘和纯结算两套数据。核验失败的口径不展示为有效 IV。
- 市场版显式追加 `--ov-script "$OV_NOTES"` 可调用本机受信任的 `ov_notes.py`，只写公开指标的 Markdown 到 `Research_Notes/TradingAgents/Reports/`，回读一致后保存 `archive.json`。原始快照和 Word 文件在本机。
- 组合需另起一次运行，不能选用云归档或混入公开报告。权重分母是证券市值。快照日与行情日不同只表示旧数量重估，不推断当前实仓与信用负债。

```bash
python -B -X utf8 scripts/research_report.py --item portfolio --account "$ACCOUNT_JSON" --trade-date 20261216 --as-of 2026-12-18T20:48:36+08:00 --out "$PRIVATE_REPORTS"
```

输出目录选在仓库外。`report.docx` 与 `report.md` 同源。用报告编号、任务编号及输入版本对照 `report.json` 和 `inputs.json`；`manifest.json` 给出文件摘要。可调用 `tradingagents.local_research.reporting.verify(directory)` 校验文件并从输入重算指标；本地摘要用于发现意外改动，不是数字签名。样本为本地数据复盘，不代表经过第九项实时多角色评审。验证命令：`.venv/bin/python -B -m pytest -q -p no:cacheprovider tests/test_research_report.py`。
