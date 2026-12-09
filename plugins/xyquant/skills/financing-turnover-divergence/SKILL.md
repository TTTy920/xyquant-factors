---
name: financing-turnover-divergence
description: 研究融资余额与沪深成交额20日均线背离，比较确认后股债、大小盘、成长价值和31个申万一级行业的历史收益，回查背离区间，并生成交互HTML和Excel底稿。通过XYQuant MCP取原始数据，在本地运行配套回测代码。
---

# 融资成交额背离研究

使用本技能的 Python 代码完成背离识别、回测、统计与交付。Python 3.12+，依赖见 `requirements.txt`。需要安装时使用当前项目的 Python 环境。不要把这项日频研究与市场观察中的 M2/社融、CPI/PPI 或中美债券收益率背离混为一谈。

## 获取数据

按 [MCP 数据接入](references/mcp-data.md) 使用当前用户已授权的 `query_market_observation`，选择 `dataset="financing_turnover_divergence"`。服务器提供五份原始 CSV；计算代码随技能安装，计算在本地执行。

普通原始值问题直接按日期和指数代码查询即可。进行回测、统计或生成报告时，需要完整历史，包括回测开始前的均线预热数据；不要只下载用户提问区间的数据。用户明确提供自己的五份 CSV 时，可直接将其目录传给 `--inputs`。

## 运行

以下 `<技能目录>` 是本 `SKILL.md` 所在目录，`<输入目录>` 使用下载器实际返回的绝对路径，`<输出目录>` 位于当前用户项目中。

```text
python <技能目录>/scripts/run.py build --inputs <输入目录> --output <输出目录>/snapshot.json
python <技能目录>/scripts/run.py summary --snapshot <输出目录>/snapshot.json
python <技能目录>/scripts/run.py statistics --snapshot <输出目录>/snapshot.json --topic credit --windows 10 60
python <技能目录>/scripts/run.py statistics --snapshot <输出目录>/snapshot.json --topic industry --sector 通信 --states downUp --windows 10 40
python <技能目录>/scripts/run.py episodes --snapshot <输出目录>/snapshot.json --direction upDown --start 2026-01-01 --end 2026-12-31 --limit 5
python <技能目录>/scripts/run.py episode --snapshot <输出目录>/snapshot.json --id <实际区间编号> --windows 20
python <技能目录>/scripts/run.py report --snapshot <输出目录>/snapshot.json --output-dir <输出目录>
```

`build` 默认选择信号和主要指数行情共同齐备的最近交易日；用户指定截止日时用 `--cutoff YYYY-MM-DD`，缺数据或非交易日时脚本报错，不自行改成其他日期。先读取 `summary` 确认实际截止日、事件数量和行业覆盖，再回答统计问题。

`topic` 可选 `credit`（股债）、`scale`（大小盘）、`style`（价值与成长）、`industry`（行业相对中证全指）；行业支持名称或原始代码。`states` 可选 `upDown`（融资升、成交额降）、`downUp`（融资降、成交额升）、`neutral`（未背离）、`global`（全部可判定日期）。未指定方向时比较两种背离，并按问题补充未背离或全样本对照。

`episodes` 按与观察区间重叠的事件筛选，每页最多50段，按返回的分页信息继续；`episode` 的编号必须取自实际结果。事件日期筛选不会改变完整样本的收益统计。需要限定期间重新统计时，当前入口不提供任意起始日重设，不把全样本结果冒充区间结果。

## 保留的计算口径

- 回测从2014-12-31开始。以国证成长有收盘价的日期作为A股交易日历，分别比较融资余额、沪深成交额各自的20日简单均线与前一交易日均线。
- 两条均线方向相反形成背离；观测日的下一A股交易日确认，连续同方向背离仅计首次确认日。未背离和全样本逐日取样。
- 收益窗口为1、3、5、10、20、40、60、120个交易日。股债比较从确认日共同收盘起算；股票内部比较从确认日开盘起算，确认日计为第1日。
- 股债使用中证全指全收益与中债新综合财富；大小盘使用沪深300与中证2000；风格使用国证价值与国证成长；行业相对中证全指。
- 沿用原代码的配对样本、均值、中位数、差值与检验。缺价格或尚未走完窗口时留空，不补零，不用持仓收益或策略净值替代指数行情。

## 回答与交付

简短查询直接给出代码返回的统计，说明实际数据截止日、方向、交易日窗口和配对样本数。`queries.py` 返回的收益百分数和收益差百分点已经换算，不再次乘100。不要根据历史均值自行生成当前买卖指令。

用户要看图或完整报告时运行 `report`，交付 `背离回测.html` 和 `背离回测.xlsx` 的文件链接。HTML 保留原面板的均值/中位数、窗口及行业切换，可直接在本地浏览器打开；Excel 沿用原版统计、检验、区间和前后收益明细。只需要一种格式时可用 `dashboard --output <文件.html>` 或 `workbook --output <文件.xlsx>`。

`snapshot.json` 是本地计算中间结果。内部任务号、下载票据、版本哈希和服务器目录不写入用户报告。数据日期或代码报错时按实际错误说明缺口，不改动原公式绕过检查。
