# OpenCode 内存交接

只在 OpenCode 与下载器位于**同一台机器**，并支持 Code Mode 的 MCP + 回环 HTTP 时使用。已有可信 stdin 的宿主优先使用 `save`。`receive` 仅绑定 `127.0.0.1`，用随机端口和单次本地 nonce，按期自动退出；不能部署为网络服务、代理到远端或在浏览器里运行。

1. 确认任务 ready 后启动下方命令。读启动行的 `port`、`local_nonce`，不是 XYQuant 令牌。每个任务启动一个接收器；`--kind` 必须选对应数据类型。

   ```text
   python <本Skill>/scripts/mcp_transfer.py receive --kind <factors或holdings> --job <任务ID> --project <项目绝对路径>
   ```

2. **在同一次 Code Mode 调用里**取得已就绪任务，并把它作为 JSON 直接 POST 到此次启动行给出的本机地址。不单独返回工具结果，不打印 `job`、下载头或异常详情，不把它拼进 shell 命令。因子示例（持仓则用 `tools.xyquant.query_stock_data({job_id})`）：

   ```js
   const job = await tools.xyquant.get_export({job_id, include_download:true});
   if (job?.id !== job_id || job.status !== "ready" || !job.download)
     return {status:"not_ready_or_not_authorized"};
   try {
     const res = await fetch(`http://127.0.0.1:${port}/mcp-job`, {
       method:"POST", redirect:"error",
       headers:{"Content-Type":"application/json", "X-XYQuant-Local":local_nonce},
       body:JSON.stringify(job)
     });
     const result = await res.json();
     return {http:res.status, status:result.status, code:result.code};
   } catch {
     return {status:"check_local_process_result"};
   }
   ```

3. `202 accepted` 仅表示任务交接已接受，不表示下载成功。本地进程用既有下载器和授权票据校验 HTTPS 下载（固定服务地址、不跟随重定向、校验文件大小及 SHA-256）。最终以**本地进程结束状态**为准。首个归因包较大，慢网下应留足本地后台任务时限；未完成就返回部分结果，不把未校验的临时文件当持仓。等待传输结束，不在传输中重发或重建任务。

## 宿主与 CLI 分工及两类通道的续传边界

**职责分离**：**宿主**负责 MCP 目录查询、创建/轮询任务、刷新短期下载票据，并通过非回显 stdin（`save`）或上述本机一次性回环（`receive`）递交完整 `ready` 对象；**CLI**（`research.py save|receive` 或 `mcp_transfer.py save|receive`）负责本地锁、HTTPS 校验下载、断点管理、清单/SHA-256 核验与落盘。CLI 不自行续 OAuth 或重查 MCP；两端均严禁打印、记录、写入文件或通过命令行参数传递 `download.ticket`、`download.url` 或 `Authorization` 头。

### 1. `--kind holdings`（预置策略持仓包，复用 `download_original.py` 分段续传）

- **无需下载与健康缓存（避免重复导出）**：仅做 `profile`、`trace`、`daily`、`history`、`compare` 或 `catalog_only` 诊断时无需下载预置持仓包。需要持仓时，宿主先调 `query_stock_data(dataset="catalog")` 读取 `original_attribution` 的 `data_version` 和 `manifest_sha256`，再先运行 CLI 预检：
  ```text
  python <插件目录>/skills/portfolio-attribution/scripts/download_original.py status --project <项目绝对路径> --data-version <data_version> --manifest-sha256 <manifest_sha256>
  ```
  返回 `ready` 即零请求复用，不再创建 `attribution_bundle` 导出；仅返回 `missing` 时才以新 UUID `request_id` 调用 `query_stock_data(dataset="attribution_bundle", data_version=..., request_id=...)`（提交响应丢失先用原 `request_id` 查询）并轮询 `job_id` 至 `ready`。同版本同清单再次 `save`/`receive` 时 CLI 核对健康缓存零 GET 返回 `ready`。
- **断流重试**：CLI 默认按 16 MiB（环境变量 `XYQUANT_RANGE_MIB` 可调为 1–256 整数）分段下载，单次运行内对断流和 408/429/5xx 最多自动重试 3 次，从已提交完整分段续传；耗尽后截去未提交尾部、保留已提交前缀并返回 `code="network_error"`（退出码 2）。宿主在票据未过期时直接用原项目、原 `--job` 和原命令重试（`receive` 须重新启动一次监听），不重新导出。
- **同任务刷新票据**：CLI 返回 `code="grant_expired"`（本地检测到票据到期或 HTTP 401/410）时，**不要重新发起导出**。已授权宿主用 `query_stock_data(job_id=<原job_id>)` 重查一次取得新票据，核对 `data_version`、`manifest_sha256`、`bytes`、`sha256` 未变后，经原非回显 `save` 或新启一次 `receive`（相同 `--kind holdings`、`--job`、`--project`）续传。
- **快照/任务过期与重新发起边界**：仅当 `query_stock_data(job_id=...)` 返回任务或快照已过期（如 410/404 `expired`）或服务端快照失效无法重开时，才重查 `catalog` 并以**新 UUID `request_id`** 申请同一版本（或目录最新有效版本）的新任务；核对新任务元数据后用新 `--job` 调用 `save`/`receive`。若重建后对象摘要变化，CLI 按完整对象身份校验断点，绝不跨对象拼接。
- **旧版断点、回退与停止边界**：同对象有效断点可继续续传；对象身份不符或损坏前缀由 CLI 清理后从 0 重取；服务端忽略 Range、强 `If-Range` 失配返回 200，或返回合法 `416`（`bytes */<total>`）时自动回退从 0 完整接收 200。收到 `code="permission_denied"`（403）或撤权立即停止；宿主无法续权或再次到期时保留项目与任务号，提示用户通过宿主原生 MCP 授权入口恢复连接后重试。

### 2. `--kind factors`（同日因子截面，复用 `factor-download/scripts/download.py` 整包下载）

- 通用因子接口走 `/mcp/downloads/<任务ID>`，**不支持 Range 字节断点，仍为整包下载**。下载前可先用 `factor-download/scripts/download.py status --project <项目绝对路径> --job <任务ID>` 核查已有缓存，已 `ready` 直接复用；同任务重跑 `save` 零 GET 复用。
- 断流时 CLI 单次最多自动重试 2 次（共 3 次整包尝试）。畸形任务（如任务号不符、含股票代码筛选、跨日范围、URL 或文件名异常、超 32 MiB 等）会先于过期校验被直接拒绝；合法任务若本地检测到票据到期或下载收到 HTTP 401/410，`mcp_transfer.py` 与 `research.py save/receive`（`--kind factors`）均统一返回 `code="grant_expired"`，且本地过期不写入缓存目录、不输出或泄露票据。CLI 不自动换票，由宿主**不重新 `create_export`**，仅传原 `job_id` 调 `get_export(job_id=<原job_id>, include_download=true)` 刷新票据后重试原命令。仅当任务本身过期（404/410）时以新 UUID `request_id` 重新发起；收到 `permission_denied`（403）或本地文件冲突立即停止。

本地缓存只写校验后的数据和无凭据状态。因子的范围记录只保存任务号、日期、SHA-256 和「无股票筛选」标记。既有授权下载脚本不接受任意服务地址，处理期间不放宽来源、缓存或 OAuth 隔离。
