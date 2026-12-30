# 条件池内的特征探索

当用户问「2025 年一季度，每日先选历史挂牌股票中 ROE_TTM 降序前 20%，再看看哪些量价特征在这批股票里与更高的未来 5 日收益相关」时，使用 `idea --mode explore`。如果用户已经给出 B 的阈值规则并只问 A+B 相对 A 的增量，使用 `incremental`。

## 固定研究口径

| 配置 | 含义 |
| --- | --- |
| `start_date`、`end_date`、`as_of` | 信号起止日含首尾，截止日同时限制结算和可用数据。需有真实交易日历及期末结算缓冲。 |
| `universe` | `all_listed` 为每日历史挂牌池，包含后来退市的股票。`provided` 使用逐日历史成员表。指数和自定义范围须明确给出类型与对应 ID 或证券名单。 |
| `base_conditions` | 固定的 A 条件列表。如 `[{"factor":"ROE_TTM","op":"top_pct","value":0.2}]`。沿用 RC16 口径，在当日原候选池内对有效值计算升序平均秩分位。前 20% 取分位严格大于 0.8，后 20% 取分位 ≤ 0.2。上界阈值以十进制计算 `1−p`，边界并列同进退。多条件可用 `base_combine` 指定交集或并集。 |
| `feature_groups`、`features` | 有序 B 候选。内置 `price_volume` 展开 32 个本地量价特征。跨类别可显式列出已授权的估值、成长与量价 ID。使用已核验的目录元数据才能按其他类别展开。 |
| `frequency`、`entry_lag`、`holding_period` | 显式给出信号频率和两个交易日参数。`daily`、1、5 表示信号 T，T+1 收盘入场，T+6 收盘出场。周末或节假日由交易日历处理。 |
| `group_count`、`interaction` | 单特征默认五分组。仅在明确要求时启用 3×3 双特征分组，例如 `{"enabled":true,"pairs":[["DEMO_EP_TTM","DEMO_SALES_GROWTH"]],"group_count":3}`。自动配对须显式确认且受 `max_pairs` 限制。 |
| `data_mode` | `strict_pit` 需要可核验的披露与版本证据。`historical_observation` 需要明确确认归档观察口径，其结果仅作为历史观察。 |

通过 JSON 内的 `sources` 或 CLI 的 `--inputs` 提供一种本地来源。常用来源包含 `prices`、`factors`、`calendar` 的 CSV 或 Parquet 路径。历史成分池另提供 `universe`，归档版本、授权和披露证据通过 `data_manifest` 声明。价格数据需包含挂牌状态和复权收盘。32 个量价特征还用到成交金额、成交量与换手率，最长窗口需要首个信号日前至少 240 个交易日。因子表保留真实的 `available_date`；观察日不能替代披露日。

多轮研究沿用上一轮已确认的规范，只修改用户指定项，每次使用新的报告目录。条件池、候选范围、期限和数据模式有歧义时先澄清。全程使用授权的本地材料，默认隐去证券列、凭据、链接及本地绝对路径。只有明确获准保留证券列时才加 `--include-securities`。

## 本地合成示例

从仓库根目录运行。安装版可将脚本路径替换为插件安装目录下对应的路径。以下例子生成 180 只虚构证券和模拟工作日历，覆盖预热、信号与结算，所有输出留在所选的本地项目内。目录 `./quant-lab-explore-demo` 应为新目录。

```powershell
$skill = 'plugins/xyquant/skills/quant-lab'
$project = './quant-lab-explore-demo'
python -I -B "$skill/examples/explore_demo.py" --project $project
python -I -B "$skill/scripts/quant_lab.py" idea --mode explore --project $project --spec explore_price_volume.json --validate-only
python -I -B "$skill/scripts/quant_lab.py" idea --mode explore --project $project --spec explore_price_volume.json --out out-price-volume
python -I -B "$skill/scripts/quant_lab.py" idea --mode explore --project $project --spec explore_cross_category.json --out out-cross-category
python -I -B "$skill/scripts/quant_lab.py" idea --mode explore --project $project --spec explore_pairs.json --out out-pairs
```

`explore_price_volume.json` 固定高 ROE 条件池并展开量价 32 项。`explore_cross_category.json` 在相同 A 池分别考察 20 日收益、合成盈利收益率和合成营收增长。`explore_pairs.json` 进一步检查后两个特征在同一批有效样本上的联合分组。三者均为历史观察合成例。

## 读报告和状态

- 先核查 A 池、B 尝试清单、方向、可得数据和 T+N 口径，再读收益差、胜率、稳定性、相关性与可用的推断。
- B 特征在 A 池当日有效样本内按升序平均秩分组，区间开左闭右。分组收益分别对应同日有效样本基准和原 A 池收益。样本缺口及负结果留在研究底稿，空值保留为空。统计证据弱、覆盖不足及样本内发现均需按报告标识解读。
- 有效报告输出本地 HTML、Excel、JSON 和 CSV。检查 CLI 的 `execution_status` 及当次产物核验。配置校验通过只说明规范有效。实际运行中描述性结果可用但有缺口时可能显示 `partial_success`，严格时点证据或必要数据不足则显示阻断。
