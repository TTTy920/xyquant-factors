# 取数与本地运行

本 Skill 依据客户版 v2.5 的分析与报告规则实现。MCP 只读取、转换数据格式和打包；指标计算、比较、贡献分解和绘图由随附 Python 脚本在用户电脑完成。Python 3.10+，依赖见本 Skill 的 `requirements.txt`。

## 两种取数方式

执行本 Skill 的分析与绘图时，显式使用 `dataset="bundle"` 下载完整基础数据，再运行本地脚本。不要用直接查询的分页数据代替本 Skill 的数据包；分析方法及报告模板见本 Skill 正文。

普通 MCP 查询可直接选择 `indices`（指数搜索与覆盖）、`constituents`（指定指数的原始成分权重）、`industry`（月度股票行业分类）、`etf_mapping`（ETF与指数关系）。服务器筛选后返回数据行，不创建下载任务。明确要求下载时也可申请 `bundle`，服务端按参数选择方式，不识别调用来源。

直接查询每页默认50行、最多200行；带原筛选条件、`data_version` 与 `next_offset` 翻页。有日期的数据集默认最新实际数据日，可用 `date` 或 `start/end`（区间最多366日）指定范围；缺期不回退。行业汇总、集中度、跨期比较、贡献分解和图表仍由本 Skill 计算。

## 授权数据

沿用 XYQuant 的 `research:read` 授权。未连接时按[登录技能](../../xyquant-login/SKILL.md)使用当前宿主的授权入口。原始数据保持在服务器；客户不需要服务器账号或行情接口账号。

1. 调用 `query_index_allocation_data(dataset="catalog")` 获取当前 `data_version`。
2. 运行 `python <本Skill目录>/scripts/data.py status --project <项目绝对路径> --data-version <版本>`。返回 `ready` 可复用；缺失、损坏、过期或版本变化时下载。
3. 调用 `query_index_allocation_data(dataset="bundle", request_id=<UUID>, data_version=<版本>)`，随后仅传 `job_id` 用同一工具轮询到 `ready`。同一次网络重试沿用请求编号；过期或版本变化后重新查目录并换新编号。
4. 将完整 ready JSON 通过可信、不回显的 stdin 交给 `python <本Skill目录>/scripts/data.py save --project <项目绝对路径> --job <任务ID>`。凭据不写入聊天、命令行参数、日志或文件。需要回环交接时用 `receive`，见[宿主交接方式](../../stock-holding-diagnosis/references/host-transfer.md)。以下载器实际返回 `ready` 为准。

数据共用 `xyquant-data/inputs/index-allocation/current/`，更新时替换该目录，不按任务复制基础数据。下载临时 ZIP 完成后删除。服务器同一版本共用固定一小时的数据包，访问不续期，到期清理；更新源文件后新版本立即可查。

包内 `members.parquet` 保留原指数成分数据；`industry.parquet` 是股票行业 Excel 的四列原数据格式转换；`mapping.json` 提供 ETF/指数名称代码对应，不包含原 ETF 工作簿其他业务字段。行业标签作为文本保存，源表的数值占位 0 保留为文本 `0`，本地分析列为未分类；行业分析使用 `sw1`，不将成分表自带的 `industry` 字段当成申万一级。

## 执行动作

```text
python <本Skill目录>/scripts/analyze.py <动作> --project <项目绝对路径> --params <JSON对象>
```

参数 JSON 只有研究参数，按宿主平台正确引用。结果为 JSON，并保存可查看的 JSON 文件和 PNG 图片；生成内容在 `xyquant-data/results/index-allocation/`。成功返回 `ok=true` 后，按 Skill 正文和报告模板组织回答，展示 `images` 中实际生成的图片。

| 动作 | 参数 |
|---|---|
| `status` | 可选 `index`，查看日期覆盖；不传时只给整体覆盖 |
| `search` | `query` 为名称或代码，`limit=30`；多个合理候选时先请用户确认 |
| `snapshot` | `index` 必填；可选 `date`、`as_of`、`classification_mode="same_month"`、`top_n=20` |
| `compare` | `index`、`start`、`end` 必填；可选 `sector`、`classification_mode`、`top_n` |
| `compare_indices` | `base`、`comparison` 必填；可选 `date`、`as_of`、`classification_mode`、`top_n` |
| `history` | `index`、`sector` 必填；默认 `months=6`，可指定 `start`、`end`、`classification_mode` |

例如查询沪深300最新完整行业配置，参数为 `{"index":"000300.SH"}`；电子行业最近六个月走势为 `{"index":"000300.SH","sector":"电子","months":6}`。

`date` 接受 `YYYY-MM` 或精确的 `YYYY-MM-DD`，缺期不自动换成其他月份。`as_of` 表示截至某日/月选择最近可用快照。未指定日期时，选有相应月份分类数据的最新快照，另外返回成分最新日期。`previous_month` 只在用户明确要暂估时使用，并在图、表、正文标注暂估。

指数代码优先直接匹配；ETF 场内代码通过源表上市地点与基金代码对应，名称歧义不自动猜测。映射源表没有生效日期时，返回空值并如实说明，不拿文件更新时间或指数历史日期代替；没有 ETF 映射也不能据成分数据存在推断当前有 ETF 跟踪。

## 计算口径

- 原始 `i_weight` 单位为百分比。所有成分权重齐全、非负且合计与100相差不超过0.10个百分点时，乘以 `100/合计` 归一化。跨期、跨指数和同一历史序列，参与比较的快照必须全部满足条件才统一归一化，否则统一使用原始已知权重。
- 股票按完整代码和分类月份关联 `sw1`。同月存在多个分类观察日时用该月最后一个观察日并展示实际日期；未匹配分类单列“未分类”，不纳入行业名次。全同的重复记录去重，冲突的同日同证券记录报错。
- CR3/CR5/CR10 为对应前三/五/十大权重之和。权重缺失时明确为已知权重口径。仅权重合计为100时提供 `sum(weight²)` 的 HHI 与 `10000/HHI` 有效成分数。
- 变化是比较期减基期；跨指数是比较指数减基准指数。百分点差乘100得到基点。行业没有记录且分类覆盖足以确认不存在时才记零；无法确认的值留空。缺失月份不插值，不把零和缺失混用。
- 指定行业的成分贡献依次分为：成分新增、成分退出、两期均存在但行业标签改变、行业标签未变的存量成分权重变化。行业标签改变时，证券对该行业的全部净贡献计入标签变化，不再分拆交互项。四类的未舍入合计必须等于行业净变动。`top_n` 限制展示明细，另返回其余成分净贡献；权重或分类不足以完整拆解时返回不可用及原因。
- 不推断价格、资金流向或调仓动机。按 `snapshot_date`、`classification_date` 和实际可比区间写报告。
