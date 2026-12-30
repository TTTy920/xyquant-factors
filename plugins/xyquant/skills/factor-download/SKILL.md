---
name: factor-download
description: 通过 XYQuant MCP 查询通用因子、Barra风格数据和策略研究资料，预览因子并沿用MCP授权下载到本地项目。
---

# 因子与策略资料

使用当前客户端发现的 xyquant MCP 工具。首次连接、授权过期或登录失败时，使用当前宿主的原生 MCP OAuth 授权入口完成登录（Codex 执行 `codex mcp login xyquant` 或按插件提示连接，Claude Code 在 `/mcp` 中选择 `xyquant`，WorkBuddy 在连接器管理中连接 `xyquant`），再继续原查询。密码和 OAuth 凭据由网站与客户端处理。权限、数据覆盖和研究资料以实际返回为准。

## 查询

- 通用因子库使用 `query_factor_catalog`。省略参数可查看目录和总数，用 `search` 搜索，用 `factor` 读取单个因子的定义、覆盖和授权日期。`preview_factor` 预览指定因子、日期和股票，最多 50 行。全市场统计使用完整导出。日期用 YYYY-MM-DD，股票用含交易所后缀的代码，例如 000001.SZ。
- 策略介绍、表现及净值使用 `query_strategy_research`，默认 `dataset="strategies"`。先搜索目录，再使用目录返回的 strategy_id。净值分页时固定 version、按 next_offset 翻页。遇到 version_changed 时从第一页重查。保留原表名称、统计期间及空值。
- 查询研究团队或团队分工使用 `query_strategy_research(dataset="team")`。省略 `search` 查看团队名单，提供关键词可检索姓名或研究方向。该入口只读取展示工作簿资料，不提供策略个股因子值。
- 仅查询目录、通用因子预览或策略及团队资料时直接返回查询结果，不创建导出任务。
- 股票与 Barra 基础数据使用 `query_stock_data(dataset="catalog")`。核对 `attribution_inputs` 与项目中 `xyquant-data/inputs/datasets/<dataset_id>/manifest.json` 的版本、覆盖范围和来源记录。复用有效数据，按需申请交易日历 `trading_calendar`、行业分类 `industry_classification`、归因行情 `attribution_market` 或风格暴露 `barra_exposures`。
- 每个缺失或过期的包单独调用 `query_stock_data`，传入对应的 `dataset`、目录给出的 `data_version` 和新 UUID `request_id`。用同一工具只传 `job_id` 轮询。把完整的 `ready` 任务通过非回显标准输入交给[基础数据下载脚本](../portfolio-attribution/scripts/download_data.py)，执行 `python3 "<脚本绝对路径>" --project "<已有项目绝对路径>"`。保留任务的完整清单字段，凭据不落盘、不写入命令行参数或日志。
- 查询风格暴露或估算日、周、月因子收益率，转交 [Barra 本地查询](../portfolio-attribution/references/barra-data.md)，无需持仓。预览只需本地计算。如本地缺包，先说明需下载的范围和大小，用户只要预览时不自动下载全市场包。组合归因交给 `portfolio-attribution`，仅在需要预置策略权重、基准权重或快照时使用 `query_stock_data(dataset="attribution_bundle")`。
- 本入口只负责目录查询、预览与授权下载，不直接计算指标或回测。本地后续研究按目标路由：因子 RankIC、分组与筛选交 `factor-research`；当前选股、净值回测、历史名单偏好学习与显式策略诊断优化交 `stock-selection`；单股画像与持仓诊断交 `stock-research`；技术信号与条件收益交 `stock-timing`；历史条件验证、对比研究与增量研究交 `quant-lab`（投资想法验证）；组合收益归因交 `portfolio-attribution`。


## 导出与下载

1. 确定因子、首尾日期、所需股票范围和实际项目目录。如果用户要求全市场，使用账号可见的全量范围。为本次请求生成 UUID，以它作为 `request_id` 调用 `create_export`。提交响应丢失时先以同一 `request_id` 调用 `get_export`，确需重试创建时复用原编号与原条件，避免重复导出。
2. 保存返回的 `id`。使用 `get_export(job_id=...)` 等待 ready，按建议间隔或每 5 秒查询。请求编号和任务编号二选一。临时网络错误有限退避重试，过期或失败时说明原因。要找回最近的任务，单独调用 `get_export(recent=true)`，最多返回当前账号的 20 条记录。
3. 用户要保存到项目时，先可用 `download.py status` 检查同任务本地缓存是否已 `ready`。确需下载时，在文件就绪后由宿主调用 `get_export(job_id=..., include_download=true)`，取得含五分钟内有效的单文件下载凭据的任务对象（沿用当前 MCP 授权，无需再次网页登录），通过非回显进程 stdin 传给 [本地下载脚本](scripts/download.py)。不要把返回值拼入可执行代码，也不要把 `download.ticket`、`download.url` 或 `Authorization` 头写入文件、日志、聊天回复或命令行参数。使用当前宿主可用的 Python 3.9+ 解释器，Windows 可用 `py -3`。

   ```text
   python3 "<Skill目录>/scripts/download.py" save --project "<当前项目的绝对路径>"
   python3 "<Skill目录>/scripts/download.py" status --project "<当前项目的绝对路径>" --job "<任务编号>"
   ```
4. 保持本地任务运行直至结束。通用因子下载走 `/mcp/downloads/<任务编号>`，为整包 200 下载（**无 Range 字节断点**），落盘到 `xyquant-data/mcp-cache/factors/<任务编号>/`，按字节数和 SHA-256 核验。0.7.0 的 `downloads/factors/<任务编号>/` 缓存可用 `status` 查询。对同一任务执行 `save` 时会验证旧文件并复制到新目录，原文件保留。归因基础数据安装到 `xyquant-data/inputs/datasets/`。只在 CLI 返回 `ready` 时报告实际绝对路径、大小和校验值。
5. 如果当前客户端仍显示旧参数列表，先刷新 MCP 连接或更新插件；不要因缺少 `include_download` 就要求用户网页登录。MCP 返回授权失效时按客户端提示重新连接；缺少 `factors:download` 时说明需补充该连接的下载权限。用户主动选择网页或运行环境无法执行本地脚本时，可打开[因子网站](https://47.103.215.251/factors/)的「最近导出」下载已有任务；网页有独立的登录会话。

## 宿主与 CLI 分工及续传边界

- **职责分离（自动动作 vs 宿主调用）**：
  - **CLI 自动动作**：本地文件锁、HTTPS 校验下载（禁重定向）、分段口默认 16 MiB（`XYQUANT_RANGE_MIB` 1–256）逐段提交与断点校验、单次运行内瞬态断流/408/429/5xx 自动退避重试、同对象健康缓存零 GET 复用、200/合法 416 自动回退全量、旧/损坏断点隔离或清理重取、整包与清单 SHA-256 校验、原子安装与脱敏错误输出。
  - **宿主必须调用（CLI 不自动执行）**：MCP 目录查询、本地无健康缓存时以 UUID `request_id` 创建导出、轮询 `job_id` 至 `ready`、经非回显 stdin（或同机单次回环 `receive`）递交完整 `ready` JSON、`network_error` 时按原任务重跑、`grant_expired` 时仅传原 `job_id` 刷新票据并重跑、仅任务/快照过期时用新 UUID 重新发起、403/`permission_denied` 或撤权时停止并引导原生 MCP OAuth 授权。CLI 不会自行续 OAuth 或重查 MCP；两端均严禁输出、打印、记录或持久化 `download.ticket`、`download.url` 或 `Authorization` 头。
- **分段范围**：归因四个基础数据包（`download_data.py`）、预置原版包（`download_original.py`）和 RankIC 三表市场包（`backtest_market_bundle.py`）共用 `xyquant_resume.py` 分段续传（默认 16 MiB，`XYQUANT_RANGE_MIB` 1–256）。通用因子导出（`download.py`）不支持 Range，中断后整包重传。
- **首次下载**：先确认本地无可用健康缓存再以新 UUID `request_id` 发起任务（避免重复导出）；等待 `ready` 后交 CLI 校验安装。
- **健康缓存**：通用因子先查 `download.py status`、预置包先查 `download_original.py status`、归因四扁平包核对本地 `inputs/datasets/<dataset_id>/manifest.json` 与目录一致，已就绪则直接复用、零请求。对同任务再次执行 `save`，CLI 复核已落盘文件与摘要一致后零 GET 返回 `ready`；若目标路径已有不同内容或不同清单，CLI 拒绝覆盖并退出（`file_conflict` 或报错），不得强行覆盖。
- **断流重试**：分段入口单次运行内由 CLI 对连接中断及 408/429/5xx 最多自动重试 3 次（共 4 次尝试），从已提交完整分段继续；耗尽后截去未提交尾部、保留已提交前缀并返回 `code="network_error"`（退出码 2）。宿主在票据仍有效时直接用原项目、原任务、原命令重试，不重新导出。通用因子 `download.py` 单次最多自动重试 2 次（共 3 次整包尝试），耗尽后由宿主凭原任务重新取票重试。
- **同任务刷新票据**：CLI 返回 `code="grant_expired"`（本地检测到票据到期或 HTTP 401/410）时，**不要重新发起导出**。已授权宿主用原工具（`get_export(job_id=..., include_download=true)` / `query_stock_data(job_id=...)` / `query_rankic_data(job_id=...)`）仅传原 `job_id` 重查一次取得新票据；核对对象标识（`data_version`、`snapshot_id`、`manifest_sha256`、`bytes`、`sha256`）未变后，经原非回显通道在同一项目重跑原命令即可续传。
- **快照过期与重新发起边界**：仅当原工具查询 `job_id` 返回任务/快照已过期（如 410/404 `expired`）或服务端无法重开快照时，才重新查询目录（如版本更新则采用新版本），并以**新的 UUID `request_id`** 申请同一范围的新任务。即使 `data_version` 未变，重建快照也会生成新 `snapshot_id` 且整包字节/摘要可能变化，CLI 按完整对象身份隔离断点，绝不跨对象拼接。收到 `code="permission_denied"`（403）、撤权或本地缓存冲突时立即停止；宿主无法续权或再次到期时保留项目与任务编号，提示用户通过宿主原生 MCP 授权入口恢复连接后重试。
- **旧版断点与服务端回退**：RC13 无字节断点；v3 扁平包断点标识不含文件数，升级到 v4 后未完成的扁平包断点会被隔离并从 0 安全重取，新包通过总清单与子清单校验安装后才清理旧断点（不破坏已有健康缓存）；RankIC 与预置包可复用同对象有效断点。若服务端未开启 Range、强 `If-Range` 失配返回 200，或返回合法 `416`（`bytes */<total>`），CLI 会清理旧标记并回退从 0 完整接收 200；损坏前缀同样丢弃后从 0 重取。
- **统一执行状态与缓存复用回执（向后兼容）**：`download.py save` / `status` 保持原有字段与退出码（`0`/`1`），新增 `execution_status` 区块（7 类规范状态：`success`、`partial_success`、`insufficient_data`、`no_result`、`authorization_required`、`retryable_error`、`failed`）。`status` 仅核验本地缓存完整性并标为离线授权未知（`authorization_state="unknown"`、`cache_reuse.decision="hit"`、`reused=false`，区分可用计划与实际复用）；`save` 命中同内容健康缓存时零 GET 实际复用（`reused=true`、`verified_sha256=true`），首次下载为 `miss`，内容冲突为 `rejected`（不覆盖原文件）。`grant_expired` / `permission_denied` 归类为 `authorization_required`，`network_error` / `busy` / `interrupted` 归类为 `retryable_error`。`execution_status` 中严禁回显票据、下载 URL 或宿主机绝对路径。
