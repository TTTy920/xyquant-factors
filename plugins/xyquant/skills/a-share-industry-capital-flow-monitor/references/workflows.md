# 本地入口参数

`original/` 中的计算和展示模块直接执行，不改写计算公式。所有参数通过原版校验。输入 JSON 的日期使用 `YYYY-MM-DD`；行业使用完整名称或数据目录中的代码。不得把当前文件中已有的截止日写死成以后每次查询的截止日。

## 五个本地入口

| 入口 | 参数和默认值 |
| --- | --- |
| `observe_sw_industry_capital` | 必填 `industry`，只接受申万一级。可选 `start_date`、`end_date`、`lookback_sessions`。默认最近 20 个交易日，最多 120；未指定终点取主选行业最新有数据的交易日，同时带下属二级。 |
| `get_sector_capital_panel` | 可选 `industries`（最多 31 项）、`level`（1/2）、`parent_industry`、`start_date`、`end_date`、`lookback_sessions`、`include_all_industries`。默认电子及子行业；默认终点对齐主选行业融资变动、超大单净额和龙虎榜净额最后共同有数据的交易日。明确区间时按原版规则选实际交易日。仅在用户要浏览全部行业时使用 `include_all_industries=true`，单次最多 120 个交易日。 |
| `get_financing_review` | `as_of_date` 默认最新，`level` 默认 1，`parent_industry` 仅 level=2 使用。`rank_by` 为 `balance_change_yuan`（默认）或 `balance_change_pct`；`rank_window_weeks` 为 1（默认）/4/12；`top_n` 为 1–20，默认 5。返回市场、完整行业对照及不重叠的前后榜。 |
| `query_sw_industry_financing` | 必填 `level`（1/2）、`start_date`、`end_date`；可选 `industries`（最多 150，省略为该层级全部）和 `frequency`（daily/weekly/monthly，默认 daily）。首尾包含，最多 3660 个自然日、1500 行。 |
| `query_stock_sample_financing` | 必填 `stock_codes`（1–200 个六位代码加 .SH/.SZ/.BJ）、`start_date`、`end_date`，可选同上 `frequency`。标准化并去重，未知证券报错。返回样本合计与市场分母、覆盖数；缺失不等于零。 |

参数示例：

```json
{"industry":"电子","lookback_sessions":40}
```

```json
{"level":2,"industries":["元件"],"lookback_sessions":20}
```

```json
{"industries":["电子","银行"],"lookback_sessions":20}
```

```json
{"level":2,"parent_industry":"电子","rank_by":"balance_change_pct","rank_window_weeks":4}
```

历史查询示例需把日期替换为用户要求的可用区间：

```json
{"level":1,"industries":["电子","银行"],"start_date":"2026-11-01","end_date":"2026-12-08","frequency":"weekly"}
```

```json
{"stock_codes":["600519.SH","000858.SZ"],"start_date":"2026-11-23","end_date":"2026-12-08","frequency":"daily"}
```

## 结果文件

面板入口保存原版 HTML，并将完整结构化结果保存为 `<入口名>.json`。Excel 沿用原版文件名：`申万<层级>_<行业>_资金观察_<首日>-<末日>.xlsx`，放在输出目录的原版内容版本子目录中。两张基础工作表及一级行业的两张二级贡献工作表、列和单位均由原版导出代码生成。

其余三个入口保存原版结构化结果 JSON，由 AI 按用户问题展示结果。需要再次查看同次查询时读取该结果目录中的实际文件。
