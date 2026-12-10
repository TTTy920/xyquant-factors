---
name: a-share-industry-capital-flow-monitor
description: 通过已授权的 XYQuant MCP 读取原始数据，在本地分析申万一级和二级行业近期资金动向、板块比较、融资复盘、行业融资余额历史及指定 A 股样本。按客户端能力交付交互面板、同次查询的 Excel 或结构化结果。
---

# A-Share Industry Capital Flow Monitor

使用当前客户端已授权的 XYQuant MCP 获取原始输入，配套本地代码完成计算和报告生成。连接或授权缺失时，按[取数与本地缓存](references/mcp-data.md)中的现有授权流程处理。

## 选择查询

| 用户需要 | 本地入口 | 参数要点 |
| --- | --- | --- |
| 单个申万一级行业的资金动向 | `observe_sw_industry_capital` | `industry` 填完整名称或行业代码，例如 `电子` 或 `270000`。 |
| 申万二级行业、指定一级下属行业或跨行业比较 | `get_sector_capital_panel` | `industries` 填名称或代码列表。二级查询可加 `level: 2` 或 `parent_industry`。仅在用户要浏览全部行业时使用 `include_all_industries`。 |
| 融资综述及行业增减排名 | `get_financing_review` | 可用 `as_of_date`、`level`、`parent_industry`、`rank_by`、`rank_window_weeks`、`top_n`。 |
| 行业融资余额历史及其占全市场的比例 | `query_sw_industry_financing` | 传 `level`、日期区间及可选的 `industries`、`frequency`。 |
| 自定义股票样本的合计融资余额和占比 | `query_stock_sample_financing` | 传 `stock_codes` 和日期区间，代码须带 `.SH`、`.SZ` 或 `.BJ`。可选 `frequency`。 |

面板按用户选择传 `lookback_sessions`，或传 `start_date`、`end_date`（含首尾，格式 `YYYY-MM-DD`）。用户省略范围时沿用程序默认的最近 20 个交易日。单次面板最多 120 个交易日。两类融资历史查询的频率为 `daily`、`weekly` 或 `monthly`。

这五个名称是本地入口，远程取数使用 `query_market_observation(dataset="capital_flow_monitor")`。

## 本地执行

1. 选择已有本地项目目录。运行环境需要 Python 3.10+、Node.js 22.12+。首次运行时在本技能 `original/` 下执行 `npm ci --ignore-scripts --no-audit --no-fund`，按随附锁文件安装依赖。Excel 使用原程序已支持的 `exceljs-community` 引擎。
2. 按[取数与本地缓存](references/mcp-data.md)读取原始输入。每次在线研究先核对最新目录版本；已校验文件直接复用。用户明确指定离线来源时，直接读取其原始数据目录。
3. 将所选入口的参数保存为 JSON 对象，再运行以下命令。详细参数和本地结果位置见[本地入口参数](references/workflows.md)。

   ```text
   python -X utf8 "<技能目录>/scripts/run.py" <入口> --project "<已有项目绝对路径>" --parameters-file "<参数JSON文件>" --output "<本次结果目录>"
   ```

   也可用 `--parameters` 传 JSON 对象。没有指定 `--output` 时，结果进入项目 `xyquant-data/results/industry-capital-flow/`。明确离线时加 `--data-dir "<用户指定的原始数据目录>"`，直接读取该目录，不复制。

## 交付结果

- 资金观察和面板查询交付本次本地运行实际生成的交互 HTML 和同次查询的 Excel，使用脚本返回的实际路径。工作簿包含区间指标与每日明细，一级行业另含二级行业贡献及逐日明细。多行业面板的 Excel 对应面板主选行业。
- 融资复盘和两类历史查询交付结构化数据，可附脚本生成的 JSON。
- 说明实际行业及日期区间，并按结果列出各指标实际截止日、口径和覆盖情况。融资余额占流通市值比与占全市场融资余额的份额按各自入口口径说明。若客户端能力或本次运行有缺项，明确哪项未取得，并用已成功获取的真实结果完成其余交付。

当前本地入口在 Excel 导出失败时会中止，不会自动生成替代 HTML；仅交付本次实际取得的结果，没有本次产物时说明失败项。
