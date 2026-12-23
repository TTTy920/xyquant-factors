# 从安装到重放

安装整个 xyquant 插件 ZIP，按客户端插件入口加载解压后的 xyquant 目录，或从已有团队市场安装包含 factor-screening 的版本。不要单独复制选股文件夹，它复用同一插件内的 factor-download、factor-synthesis 和公共目录校验。确认可发现 xyquant:factor-screening。使用 Python 3.10+，以下 PowerShell 示例把路径换成客户真实路径。MCP 由宿主连接插件的公开 Streamable HTTP 地址并完成浏览器 OAuth。用 query_factor_catalog 查询 ROE_TTM 验证账号，切勿把密码或令牌交给脚本。

```powershell
$skill = 'C:\Plugins\xyquant\skills\factor-screening'
$project = 'D:\客户项目'
$inbox = Join-Path $project 'xyquant-data\inputs\factor-screening'
$entry = Join-Path $skill 'scripts\screen.py'
python -m pip install -r "$skill\requirements.txt"
python $entry --help
New-Item -ItemType Directory -Force -Path $inbox
```

日常直接对助手说“在我的自选股中，2026-12-18 ROE_TTM 原始分位至少 50，按 ROE_TTM 和 EP_TTM 等权且越高越好，给前五，列原因”。自选股须在本地给出明确代码。示意规则片段为 `"pool":{"type":"custom","codes":["000001.SZ","600000.SH"]}`。提供代码不代表同意上传，默认任何外发请求都不携带名单。只有客户明确同意本次发送自选代码给 XYQuant 时才在 pool 内加 `"allow_upload":true`，不接受数字或字符串代替布尔值。助手核实权限、规则及可用日后代办以下步骤。没有股票名称映射时仅显示代码。

## 文件格式

没有本地基础库时直接使用 [授权 MCP 快照](snapshots.md)，不需要下载六套市场数据。模板采用 mcp-sw1，必须同时提供 --snapshots。下面的客户自带快照示例是另一种明确指定来源的方式。

输入放在上述 inbox 中，用 UTF-8 JSON。先按客户要求编辑 [rules.json](../examples/rules.json)，下例为指定日期、指数成份和一个打分项。必须有真实任务才能运行，示意快照只解释结构。

```json
{
  "date":"2026-12-18", "pool":{"type":"index","name":"示例指数"},
  "score":[{"id":"ROE_TTM","direction":"descending"}],
  "conditions":[{"id":"EP_TTM","kind":"raw","op":">","value":"0","unit":"原始比值"}],
  "industry":"snapshot", "top":5
}
```

context.json 的示意结构如下。两只示意股票达不到默认 20 只门槛，实际必须使用完整成份。

```json
{
  "index":{"name":"示例指数","source":"客户确认的指数月报","date":"2026-11-30","codes":["000001.SZ","600000.SH"]},
  "industry":{"date":"2026-11-30","source":"客户行业表","labels":{"000001.SZ":"银行","600000.SH":"银行"}}
}
```

- pool.type 为 authorized 时只写 type，使用实际导出中符合 A 股代码规则的并集。custom 另写 codes，index 另写 name 和上下文 index。成份及自选上限 10000，代码规范化后不得重复。分页成份可把 index.codes 换成 pages 数组，每页含 date、version（字符串）、offset（首为 0）、next_offset（末为 null）、total 和 codes。日期、版本、总数、偏移、收齐及去重均校验。快照源真实性、是否最近可得以及中间调样需宿主和客户核实。
- 对话默认明确写入行业 mcp-sw1，客户可选 mcp-zx1。旧规则省略 industry 或明确 auto 时只读本地 xyquant-data/inputs/datasets/industry-classification 下经清单校验的 monthly.parquet，用不晚于选股日的最近一张月末表。无表或缺分类显示未知，损坏清单不自动忽略。off 不读，snapshot 需如上提供规范代码标签。集中度是各行业入选只数占实际返回只数的比例，不是持仓权重。
- date 为 latest 时 context 还需 availability，上海当日起倒序逐日列举，最后一行必须是第一个已核实的共同日。例如假设今天为 2026-12-19，模板的记录可为 `[{"date":"2026-12-19","available":[]},{"date":"2026-12-18","available":["ROE_TTM","EP_TTM"]}]`。如实际日期不同要重新核对。这里由宿主提供目录和预览核查结果，脚本校验连续性和导出当天内容，不能自行证明其他日期没有数据。固定日不能附 availability。固定日、非指数且无客户行业表可省略 --context。
- 1–10 个不同打分 ID。全部不写 weight 则等权，否则每项给字符串，例如 "30"、"30"、"40" 或全用百分数，非负，按总和归一，零权重不参与共同池，仍可单独作为条件。方向用 ascending（小优）或 descending（大优），目录缺失用 unspecified 加 override。最低共同数 minimum 默认 20，可设 2–100000。top 取 1–10000。最多 30 条 conditions，op 支持 >、>=、<、<=、=、!=，value 为十进制字符串；raw 必填单位，程序不自动换算，percentile 为 0–100。
- 原始分位按各因子有效池从小到大取 100×(平均秩−1)/(N−1)，只有一只有效时分位未定义，按缺失处理。打分只用过滤前所有正权重因子共同有限的股票，按方向从差到好算相同公式，常量为 50。无穷、空和缺行均不填零。条件先独立统计，再按顺序取交集。总分用精确权重和秩，按未舍入分数降序，完全同分共享竞争名次，如 1、2、3、3、5。股票代码只用于同分组内展示。若取前 3，则前两只确定入选，两只并列第 3 的股票整组待定，剩 1 席。若取前 4，同分组全部入选。若 5 只全同分且取前 2，确定入选为零、5 只待定、剩 2 席，不计算行业占比。

## 运行与复验

```powershell
python $entry plan --project $project --rules "$inbox\rules.json" --context "$inbox\context.json"
# 以下 save 仅由宿主用进程 stdin 交接，不能把凭据粘贴到终端
python $entry save --project $project --job <任务编号>
python $entry run --project $project --rules "$inbox\rules.json" --context "$inbox\context.json" --jobs "$inbox\jobs.json"
```

plan 只生成请求参数，每批最多 10 因子、1000 代码。默认自选池和授权 A 股的 plan 返回 codes=[]，调用预览、导出及行业接口均省略代码过滤。默认自选池只接受授权同日完整截面任务，在本地取自选名单与各因子授权导出代码并集的交集后计算有效分母。名单外的股票不参与分位、打分或行业统计，未出现在任何导出中的自选代码不计入分母。遇到全截面权限或限额不足应停止，绝不能自动改为定向。已获许可的定向任务按因子分别核验代码分片互斥且合计完整，不接受任意子集。仅将本次账号可见范围提交给 MCP，定向代码会发送到服务端，不上传客户权重、行业表或筛选阈值。导出每次一个日期，单因子 Parquet 或 ZIP，多因子 ZIP 每个 ID 一个同名 Parquet，列 date、stock_cd、alpha。压缩包及单成员均不超过 32 MiB，展开合计最多 128 MiB，每个因子分片最多 10 万行。每条任务须经本技能 save 或 receive，最多 400 条；jobs.json 形如 `[{"job":"32位小写十六进制任务号","sha256":"64位小写十六进制摘要"}]`。导出权限不足、过期、内容校验失败、超限、重叠或不完整时先纠正来源，禁止删块拼榜。

结果目录为 xyquant-data/results/factor-screening/随机编号，包含 candidates.csv、boundary.csv、report.md、rules.json、metadata.json。success 和 partial_success 退出 0，后者表示确定入选不足 N 只（包括边界同分待定）。count 是确定入选数，boundary_count 是待定数，remaining_slots 是剩余名额。candidates.csv 仅含确定入选，boundary.csv 仅含待定组，表中均列竞争名次和剩余名额。行业占比按确定入选计算。no_result 退出 2，保留报告和空表；error 退出 2，核对错误后再运行。保留 stdout 返回的 sha256 作为独立的规范化元数据摘要（非文件原始字节哈希）。规则、快照、候选和摘要均按客户私有数据管理，不打包分享。

```powershell
python $entry replay --project $project --metadata "$result\metadata.json" --sha256 $digest
```

$result 和 $digest 分别来自原运行 output 和 sha256。旧 screen-v1 的定向缓存仅可通过 replay 用原 metadata.json 和独立摘要在本地复核，复原旧结果校验通过后生成 screen-v2 修正名次和待定组，legacy_digest 保留原摘要。旧缓存不授权新的上传，普通 run 不接受未经许可的定向任务。重新取数前需重新确认是否允许上传。保留原项目缓存和行业版本，重放会核对全部输入及结果，变化则停止。要滚动到新一期，把 rules.json 复制到输入目录，重新获取最新上下文、授权和任务，重新 plan 与 run。未核实停牌、ST、涨跌停及成交能力，不构成投资建议。
