# 取数与本地运行

本 Skill 依据客户版 v2.5 的分析与报告规则实现。MCP 只按条件读取并返回数据；指标计算、比较、贡献分解和绘图由随附 Python 脚本在用户电脑完成。Python 3.10+，依赖见本 Skill 的 `requirements.txt`。

## 按需直接取数

沿用当前宿主的 XYQuant MCP 授权。每次新的分析任务先调用 `query_index_allocation_data(dataset="catalog")`，将完整响应交给：

```text
python <插件目录>/shared/inline_data.py begin --project <当前项目绝对路径> --tool query_index_allocation_data --catalog <目录响应JSON文件>
```

也可省略 `--catalog`，通过 stdin 传入完整响应。目录查询不生成下载任务。未连接时按[登录技能](../../xyquant-login/SKILL.md)使用宿主授权入口。

随后运行下文的本地动作。取数与计算按以下循环进行，直到返回 `ok=true`：

1. 若动作返回 `status="needs_data"`，按它给出的 `tool` 和 **完整 `arguments`** 调用 MCP。不要改筛选条件或略过分页。
2. 将工具完整原始 JSON 响应原样保存到返回的 `response_file`。使用宿主提供的响应转存能力，不手工重写数值、不只保存展示摘要。
3. 运行：

   ```text
   python <插件目录>/shared/inline_data.py ingest --project <当前项目绝对路径> --tool query_index_allocation_data --request <request_file> --response <response_file>
   ```

4. 重新执行相同动作及参数。脚本会继续提出下一页或下一张必要表的查询，资料齐全后才开始计算与绘图。`needs_data` 的退出码为3，表示等待取数；实际失败为2。若返回的是目录请求，先执行本节的 `begin`。

每页最多200行；历史区间由脚本拆成不超过366日、互不重叠的查询。一轮固定 `data_version`，逐页核对筛选条件、列、总行数和翻页链。版本变化或授权失败时停止，重新查询目录后继续；不得拼接不同版本或用不完整数据计算。

工具只返回数据，不生成 ZIP、下载任务或下载链接。必要的查询行保存在项目 `xyquant-data/inputs/index-allocation/queries/`，供本地计算复用；完整响应接收后删除交接文件。缓存一小时内可复用，新任务仍需核验目录，版本变化时替换受管理的缓存。先读取指数/ETF目录与实际快照日期，再查询本次指数和月份的成分、以及对应股票的行业分类；不会拉取全部指数成分历史。同一版本的目录和已查月份可复用。行业占位0按原规则列为未分类，行业分析只使用 `sw1`。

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
