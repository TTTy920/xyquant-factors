# 安装与使用说明（stock-research V1）

## 1. 插件安装（三端通用）

安装完整的 `xyquant` 插件包（ZIP 或本地市场目录），不要单独复制 `stock-research` 子目录——它复用同插件内的 `factor-download`、`factor-synthesis`、`xyquant_data.py` 与 `xyquant_flat.py` 安全校验链路。

- **Codex**：打开「插件」，添加含 `.agents/` 与 `plugins/` 的本地市场目录，安装 `xyquant`，确认发现 `xyquant:stock-research`。
- **WorkBuddy**：打开「插件市场」，添加含 `.codebuddy-plugin/` 与 `plugins/` 的市场来源并安装 `xyquant`。
- **Claude Code**：执行 `/plugin` 添加含 `.claude-plugin/` 与 `plugins/` 的本地目录，安装 `xyquant@xyquant`。

首次使用前按宿主原生 MCP OAuth 授权入口完成 XYQuant 浏览器授权（Codex 执行 `codex mcp login xyquant`，Claude Code 在 `/mcp` 中连接 `xyquant`，WorkBuddy 在连接器管理中连接 `xyquant`）。请使用 Python 3.10+ 安装依赖：

```powershell
$skill = '<插件安装目录>\xyquant\skills\stock-research'
$project = '<客户项目绝对路径>'
$inbox = Join-Path $project 'xyquant-data\inputs\stock-research'
$entry = Join-Path $skill 'scripts\research.py'
python -m pip install -r "$skill\requirements.txt"
python $entry --help
New-Item -ItemType Directory -Force -Path $inbox
```

## 2. 直接个股画像流程

1. 准备 `request.json`（可参考 `examples/direct-request.json`）与 `context.json`（含 `query_factor_catalog` 逐项核对后的 `catalog` 与可选 `securities` 名称消歧目录）。
2. 如使用默认 `industry: "mcp-sw1"`，由宿主通过 `query_index_allocation_data` 锁定同一 `data_version` 完整拉取 `industry_dates` 与不晚于研究日最新日期的 `industry` 全量分页（省略 `codes`），保存为无凭据 `snapshots.json`。若同时附带指数 `constituents` 分页，脚本也可自动提取其中的证券简称用于名称消歧。
3. 运行 `plan` 检查消歧、日期、目录核对并生成取数计划：

```powershell
python $entry plan --project $project --request "$inbox\request.json" --context "$inbox\context.json" --snapshots "$inbox\snapshots.json"
```

4. 按 `plan` 输出由宿主调用：
   - `create_export(factors=[...], start=T, end=T, request_id=UUID)`（**不传 `codes`**），轮询 `get_export` 至 `ready` 后取 `include_download=true`；
   - 通过可信非回显 stdin 送入 `research.py save`（或 OpenCode 本机回环 `research.py receive`），切勿把下载票据写入文件、日志或命令行：

```powershell
# 仅由可信宿主进程通过 stdin 传入 ready 任务 JSON
python $entry save --project $project --job <32位任务ID>
```

   - 将 ready 返回的 `{"job": "...", "sha256": "..."}` 写入 `jobs.json`；
   - 调用 `query_market_observation(dataset="stock_financing", metric="balance_yuan", codes=["<标的代码>"], start="<T-7>", end="<T>")`，保存无凭据响应为 `financing.json`。
5. 执行 `run` 生成全套交付物：

```powershell
python $entry run --project $project --request "$inbox\request.json" --context "$inbox\context.json" --snapshots "$inbox\snapshots.json" --jobs "$inbox\jobs.json" --financing "$inbox\financing.json"
```

## 3. 从 `factor-screening` 候选或边界追溯

已有一次通过校验的 `factor-screening` 输出目录 `<screen_out>` 和独立摘要 `<screen_sha256>` 时：

1. 将 `request.json` 设为 `"mode": "screening_trace"`（可省略 `date` 自动沿用原榜冻结日期，参考 `examples/screening-trace-request.json`）。
2. 在 `plan` 与 `run` 中同时传入 `--screen-metadata` 与 `--screen-sha256`：

```powershell
python $entry run --project $project --request "$inbox\trace-request.json" --context "$inbox\context.json" --snapshots "$inbox\snapshots.json" --jobs "$inbox\jobs.json" --financing "$inbox\financing.json" --screen-metadata "<screen_out>\metadata.json" --screen-sha256 "<screen_sha256>"
```

脚本会独立重算原榜规范化 SHA-256，确认标的是否处于确定入选或边界待定组，并原样冻结原榜日期、打分分母、排名、总分、分项贡献与同分/剩余名额；若摘要不符或标的未上榜，立即报错停止。

## 4. 持仓诊断（`diagnosis`）与全景合并（`full`）模式

### 4.1 轻量持仓诊断（`diagnosis`）

仅需四因子 30% 分档判断、4 个预置策略两期持仓对比与宿主联网公告/新闻核验时，跳过行业快照与融资余额，支持直接对话输出（默认不落盘）：

```powershell
# 方式 A：直接调用 diagnosis 子命令（与原 diagnosis.py 参数 100% 兼容）
python $entry diagnosis --stock 600519.SH --project $project --factor-job <任务ID> --factor-date YYYY-MM-DD --factor-sha256 <SHA-256> --attribution-version <归因版本> --manifest-sha256 <清单SHA-256> --context-stdin

# 方式 B：通过统一 run --mode diagnosis 调用（复用 jobs.json 因子缓存）
python $entry run --mode diagnosis --project $project --request "$inbox\request.json" --jobs "$inbox\jobs.json" --attribution-version <归因版本> --manifest-sha256 <清单SHA-256> --context-stdin
```

归因持仓包可通过 `python $entry save --kind holdings --project $project --job <任务ID>`（或兼容脚本 `mcp_transfer.py save --kind holdings ...`）经非回显 stdin 安全落盘；发起 `attribution_bundle` 导出前请先用 `../portfolio-attribution/scripts/download_original.py status` 核查同版本健康缓存避免重复导出，断流重试、`grant_expired` 同任务换票、快照过期重建与停止边界详见 [可信交接](host-transfer.md)。仅做 `profile` 或 `catalog_only` 诊断时无需下载预置持仓包。

### 4.2 全景研究 + 持仓诊断（`full`）

在 `profile` 基础上同时生成独立分区的四因子判断、策略两期持仓与公司新闻（复用同日 10 因子导出，无需重复导出 4 因子）：

```powershell
python $entry run --mode full --project $project --request "$inbox\request.json" --context "$inbox\context.json" --snapshots "$inbox\snapshots.json" --jobs "$inbox\jobs.json" --financing "$inbox\financing.json" --attribution-version <归因版本> --manifest-sha256 <清单SHA-256> --diagnosis-context "$inbox\diagnosis-context.json"
```

完整研究默认检查画像和四因子判断。提供归因版本和清单摘要、选择 `--strategy`，或在上下文中提供 `holdings_catalog`，即请求持仓核验。只有持仓目录时可展示历史覆盖，完成核验仍需已校验的本地归因数据。未请求持仓时，`execution_status.warnings` 会提示该项已省略。

请求项未完成但仍有可用画像或诊断内容时，返回 `partial_success`（退出码 0、`ok=false`），原因见 `execution_status.gaps`。若两部分均无有效内容，退出码为 2，按数据缺失或校验失败返回执行状态。报告文件仍可用于检查输入与数据缺口。

`full` 模式下，四因子机械判断（`four-factor-30pct-v1`）与策略持仓、公司新闻严格隔离在独立分区与独立 Excel 工作表（`持仓诊断参考`、`策略持仓变化`、`公司新闻与影响`），不改变上方画像结论、`factors.csv` 或 `risks.csv`。

## 5. 交付物与退出码

`profile` / `full` 输出原子写入 `<客户项目>/xyquant-data/results/stock-research/<UUID>/`：

- `report.md`：中文核心摘要 + 完整研究正文（`full` 模式附独立「持仓诊断参考」分区）
- `report.html`：纯离线自包含图表报告（内联 SVG，零外链脚本/字体）
- `research.xlsx`：7 张结构化工作表（`full` 模式额外增加 `持仓诊断参考`、`策略持仓变化`、`公司新闻与影响` 共 10 张）
- `factors.csv` / `risks.csv`：UTF-8 BOM、防公式注入的画像明细与风险表
- `metadata.json`：无凭据审计元数据与规范化 SHA-256 摘要

退出码：`0` 表示 `success`、`partial_success`、`planned` 或 `ready`；`2` 表示 `no_result`、`ambiguous`（名称需消歧，stdout 列出候选）或 `error`。
