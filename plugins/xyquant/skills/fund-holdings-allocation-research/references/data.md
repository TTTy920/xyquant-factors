# 取数与绘图

## XYQuant 授权取数

默认调用 `query_fund_holdings_data`，传 `dataset="allocation_inputs"` 和基金完整代码 `fund`，例如 `006803.OF`。仅有名称或无后缀代码时改传 `query`。两者只用一个，日期、范围、对比指数都在本地指定。候选太多时先用 `dataset="funds"` 查候选并确认份额。已有授权须包含 `research:read`。不用另行索取账号或密钥。

用 Python 3.10+ 和本技能的 `requirements.txt`。将工具返回的完整 JSON 对象作为单行从标准输入传给下面的命令。使用查询时的原代码或名称。凭据不写入文件、命令参数、日志或报告。

```text
python -B -X utf8 scripts/xyquant_inputs.py history --mcp-input stdin --fund 006803.OF --start 2022-06 --date 2026-06 --out-dir results
python -B -X utf8 scripts/xyquant_inputs.py compare --mcp-input stdin --fund 006803.OF --scope heavy --date 2026-09 --out-dir results
```

也可用 `--mcp-input receive`，按监听输出向 `http://127.0.0.1:<port>/mcp-job` POST 同一 JSON 对象。请求头 `Content-Type` 设为 `application/json`，`X-XYQuant-Local` 设为本轮的 `local_nonce`。仅使用本机一次性接收器，等待脚本最终结果。

本地入口支持下文全部分析动作与原参数，在线取数不传 `--data`。用同一授权版本的份额资料、基金持仓、分期合同、月度权重和行业数据。取数期间若遇版本变动或凭据失效，重新查询 `allocation_inputs`，不混用旧查询或本地快照。按需取数的临时目录自动清理。只需原始持仓行时仍可查 `funds`、`full_dates`、`heavy_dates`、`full_holdings` 和 `heavy_holdings`。

指定 `--out-dir` 后，读取 `result_path` 和 `report_path`，按问题筛选重点并补全所需明细。图件和初稿使用相对路径，移动时保留在同一目录。显示 `chart_path` 前确认文件可读。缺中文字体或当前聊天不能预览时，给可用附件及主要数据，不写占位链接。

## 本地授权数据

在本技能目录使用下列命令。默认数据目录为相邻的 `data`，也可加 `--data` 指定同一批次的完整目录。命令行的披露截至日参数为 `--as-of`。

```text
python -B -X utf8 scripts/analyze.py compare --fund 006803.OF --date 2026-06-30 --out-dir results
python -B -X utf8 scripts/analyze.py history --fund 006803.OF --start 2022-06 --date 2026-06 --out-dir results
python -B -X utf8 scripts/analyze.py changes --fund 159678.SZ --benchmark 000905.SH --out-dir results
python -B -X utf8 scripts/analyze.py holdings --fund 015679.OF --scope heavy --as-of 2026-10-31 --out-dir results
python -B -X utf8 scripts/analyze.py profile --fund 006803.OF --date 2026-09 --scope heavy --out-dir results
python -B -X utf8 scripts/analyze.py compare --fund 006803.OF --date 2026-09 --scope heavy --out-dir results
```

## 核查结果

`status=ok` 才读取可比差值。历史分析还要查看 `coverage`、`missing_periods` 和各期 `status`。若 `needs_benchmark`、`benchmark_unavailable`、`unavailable` 或 `classification_missing`，说明具体缺口，保留已有持仓和相关时期的数据。缺权重或缺分类不能解释成零配置。

## 行业计算结果

相对比较需要 2.0.4 版分析结果，已有旧报告需按新版重新计算。以同批次月末索引和权重的核验状态为准，未核实月份按提示保留基金侧数据。
- 当 fund_identity.product_structure 为 etf_feeder 或 fof 时，读 scope_note。比较受限时状态为 lookthrough_required。直接持股仍可查，不能推算所投基金的行业。
- peak_unclassified 为多期各侧最高未分类权重和日期。quality.classification_by_index 记录复合基准各指数剔除前权益比例、未分类贡献和在已分类组合中的实际占比，百分数以 100 为满额。分页仍须来自同一份报告和同一数据批次。

完整持仓使用 `industry_basis=classified_normalized`。指数先合成，再剔除行业未知的证券。逐期读取基金和基准的 `unclassified_pct`、`unclassified_count`，注明原组合剔除比例和数量。双方各自按已分类权重归一化，偏离读 `gap_pp`。原始持股明细和集中度不重算。任一侧没有可归类权重时跳过该期行业比较。

### 季报重仓

- `fund.industry_basis=disclosed_of_all_stocks`。按 `stock_count` 和 `weight_sum_pct` 说明全部披露记录数及覆盖率，按 `fund.industries` 和证券代码说明行业与个股。A 股、H 股分列。仅问季报持仓或行业时不引入基准。季报图只画已披露的行业分布，不画偏离或热力图。
- 仅当客户明确询问偏离、且比较成功时，按比较结果顶层 `industries` 的 `direction` 统计全体可比行业，排除「未分类」。统计后再筛选展示行，不能按筛出的行计数。只有基金侧资料时不统计方向。
- 后台逐个行业判断。已披露且可归类到该行业的权重是已知部分。判断上界时，假设其余未披露或未分类股票全部归入该行业。各行业上界不能相加。**这两句假设和方向待确认的行业数须写进比较正文。**
- `direction=超配` 时最小幅度取 `gap_lower_pp`，`direction=低配` 时取 `-gap_upper_pp`。先核实方向，再用未舍入幅度向下截取两位小数，不从已格式化的权重做减法。仅在正文和表格写「至少超配…个百分点」或「至少低配…个百分点」。不足 0.01 个百分点时只写「可确认超配」或「可确认低配」。`direction=待确认` 时只写「方向待确认」。区间触及零时不确认超配或低配。
- 权重及差值的上下界只供后台判断。不要将原始区间、数值上界或季报偏离点值抄入客户材料。`fund_stock_count=0` 只说明重仓记录中未见该行业，展示为「未披露」。未取得分类或基准数据时说明缺口，不填零。

## 图中的基准信息

按单期的 `benchmark_selection`、两期的 `before` 和 `after`、多期的 `observations` 逐期核对，指数快照日查 `quality.dates`。

1. 合同原始业绩比较基准只用已核实的当期 `benchmark_selection.raw` 或 `contract_context.raw`。指定指数时核对 `benchmark_selection.display_contract.raw`。保留原文中的非权益项、比例、币种和折算条件。必要时按同一来源、同一报告期单查 `resolve`，使用完整报告期末日期且不传 `benchmark`。查不到原文就省略，不从指数名称、代码或比例反推。
2. 归一化后的权益基准用 `benchmark_selection.components` 中的指数名称 `weight_index_name`、取数代码 `code` 和权益比例 `equity_weight`，按 `ratios` 核对各代码的合计。比例从小数换算为百分比。单一权益指数也标 100%。缺少名称时先向同一来源核实，仍无法核实时保留代码，不编造名称。
3. 客户指定指数时明确标注「客户指定指数」及实际比较权重，不把指定指数当作合同原文。条款或权益组合变化时，结合各期原文、`effective_from`、`effective_to` 和 `ratios` 在图中分期列明。仅有各期观察值时只标报告期，不推断变更生效日。
