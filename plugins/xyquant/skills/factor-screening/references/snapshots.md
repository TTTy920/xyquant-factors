# 无本地基础库的客户路径

示例请求“2026 年 12 月 18 日，在上证50成份中筛选 ROE_TTM 原始分位不低于 50 的股票，按 ROE_TTM 和 EP_TTM 等权、越高越好，取前 5，给我申万一级行业分布。”

```json
{
  "date":"2026-12-18", "pool":{"type":"index","name":"上证50"}, "industry":"mcp-sw1",
  "score":[{"id":"ROE_TTM","direction":"descending"},{"id":"EP_TTM","direction":"descending"}],
  "conditions":[{"id":"ROE_TTM","kind":"percentile","op":">=","value":"50"}],
  "top":5
}
```

由已授权宿主代为读取 XYQuant MCP。不要让客户手抄数千条记录。所有快照都通过 query_index_allocation_data 的 inline 数据页取得，不需要把归因包、ETF 映射或某一期权重当作历史成份。

1. 先读 dataset=catalog，锁定 data_version。逐页调用时沿用同一查询条件和版本，limit 至多 200，首 offset=0，之后沿用 next_request 或 next_offset，直到 next_offset 为 null。换版、掉页或总数变化均停止，重新取得同一版本的所有页。
2. 指数池用 indices 按 query 搜代码或名称，确认唯一匹配。例中代码为 000016.SH。用 index_dates 指定 index_code 读取全部实际日期；industry_dates 读取全部行业日期。两个日期列表各自取不晚于因子日的最大日期；不存在就停止，不能用未来月末。12 月 18 日示例两者均为 2026-11-30。若用 latest，每次重新找共同因子日并重新检查快照。
3. constituents 传 index_code 与选定 date，不筛代码，保留全体成份。industry 传其独立选定的 date，仅指数池和客户明确许可本次上传的自选池（pool.allow_upload=true）可按代码 codes 分块，分块须互斥且覆盖整个请求池，每块从 offset=0 完整翻页。授权 A 股和默认自选池必须省略 codes，按完整授权行业分页读取后仅在本地与自选股相交。不能将自选代码拼入 query、其他筛选或分页参数。若权限或限额不足请停止并说明，严禁回退上传。mcp-sw1 用 sw1，mcp-zx1 用 zx1，空、0、缺行一律归到未知。两种行业不拼接。若明确不需要行业则写 off 并省略两个行业数据集。
4. 将每次调用返回的业务对象（含 dataset、query、data_version、offset、next_offset、total_rows、returned_rows、limit、operation、delivery、rows）按顺序放入本地 snapshots.json。外层为对象，键为 indices、index_dates、constituents、industry_dates、industry，各值是完整响应页数组。非指数池省略前三项。只保存这些无凭据的业务页，不能保存调用头、账号或宿主日志。不得混入本地行业或 context 中的手工指数和行业。程序独立核查版本、全页、日期、筛选范围、成份唯一性及行业覆盖。对话中说明快照日期和标签覆盖数，不能承诺调样日之间没有变化。
5. 按 [客户说明](usage.md) 设置路径，在 inbox 放 rules.json 和 snapshots.json。以下固定日示例无需 --context；latest 另加 --context 指向只含 availability 的文件。

```powershell
python $entry plan --project $project --rules "$inbox\rules.json" --snapshots "$inbox\snapshots.json"
# 宿主按返回请求取得因子、交接给 save，写入 jobs.json
python $entry run --project $project --rules "$inbox\rules.json" --snapshots "$inbox\snapshots.json" --jobs "$inbox\jobs.json"
```

输出 metadata.json 固化本次所选成份、行业标签、实际日期、MCP 版本和已校验因子任务。replay 不重取线上最新数据。切换来源要明确改规则并重新执行。
