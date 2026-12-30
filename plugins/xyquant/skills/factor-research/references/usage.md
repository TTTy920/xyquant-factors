# 执行、重放与多轮参数

## 命令示例

在仓库根目录执行，客户安装后把脚本路径改为安装目录对应路径。

```powershell
python -B plugins/xyquant/skills/factor-research/scripts/research.py rankic --project X:/project --config X:/project/xyquant-data/inputs/rankic/q1.json
python -B plugins/xyquant/skills/factor-research/scripts/research.py factor-lab run --factor EP_TTM --factor ROE_TTM --pool csi500 --start 2025-01-02 --end 2025-03-31 --obs-freq weekly --neutralize raw,industry_cap --horizons 1,5,10 --quantiles 5 --same-scope --data-spec data.json --out results
python -B plugins/xyquant/skills/factor-research/scripts/research.py selection fit --config selection.json --factor-file factors.csv --market-file market.csv --out results
python -B plugins/xyquant/skills/factor-research/scripts/research.py selection evaluate --config selection.json --frozen-spec results/fit/frozen_spec.json --factor-file factors.csv --market-file market.csv --out results
python -B plugins/xyquant/skills/factor-research/scripts/research.py export --frozen-spec results/fit/frozen_spec.json
```

`rankic` 调用 `../factor-rankic/scripts/rankic.py`。核对 [RankIC 数据契约](../../factor-rankic/references/data-contract.md)。经典口径每个观测日计算因子与下一周期复权收盘收益的 Spearman，默认至少 20 股。全 A 使用历史在市与授权交集，日历和市场数据来自项目扁平数据集。观测日期限制因子时间，下一周期终点按实际交易日历确定。尾期缺覆盖留空，ICIR 不年化。

`lab` 调用 `../factor-rankic/scripts/factor_lab.py`，通过 `shared/factor_lab_engine` 和 `shared/factor_lab_data` 使用逻辑长表或现有数据缓存。批量比较默认共同样本，显式指定频率以复现期序，以引擎的实际参数报告为准。观测日、成交日、收益终点和数据截止分开。比较报告的 `periods.csv`、`summary.csv` 和已审核输入版本，组别或净值不完整时保留原有缺失标记。

`selection` 调用 `../factor-selection/scripts/selection.py`，复用 `shared/factor_selection_engine`。运行环境和依赖沿用 [RankIC 依赖](../../factor-rankic/requirements.txt) 和 [筛选依赖](../../factor-selection/requirements.txt)。以引擎的 stdout JSON、退出码和落盘报告判断执行结果，核对逐期明细与原摘要。旧绝对路径和原脚本名可继续调用。重放时固定参数、行情可用截止、数据版本、冻结文件与输入范围。

`rankic-transfer` 精确转发已有的 `rankic_transfer.py` 授权交接流程，只对本次明确授权的就绪任务执行；MCP 负责导出因子值，市场数据与计算在本地。私有名单仅在本地筛选，无可用的授权且无需传名单的导出范围时停止。不要把票据、下载 URL、请求头或名单写入对话快照、日志或报告正文。

## 统一执行状态、计算前预检与转发边界

- **向后兼容 `execution_status`**：`rankic.py`、`factor_lab.py`、`selection.py`、`selection_to_strategy.py`、`rankic_transfer.py` 以及 `research.py` 自身终止路径（`context --resolve-only`、`export` 与封装错误）均保留原有命令、退出码与顶层 JSON 字段，并附加 `execution_status`（7 类规范状态：`success`、`partial_success`、`insufficient_data`、`no_result`、`authorization_required`、`retryable_error`、`failed`）。纯 `route` 路由/交接保持原字典，不宣称已执行。不以退出码或预检通过代替执行成功；生成报告目录的命令均执行当次产物完整性与防旧核验（`artifacts`），逐次变化的文件字节与 SHA-256 摘要落盘至独立审计记录（`rankic` 为 `xyquant-data/.audit/rankic/<task_id>.json`，`lab`/`selection` 为 `<输出目录>/execution_audit.json`），stdout 仅保留稳定的核验结论与文件清单，确保旧直调与转发输出完全等价。
- **计算前预检与缺口区分**：`rankic`、`lab`、`selection` 在核心计算前运行只读离线预检（`preflight`），披露可用范围（`available_range`）且绝不静默缩窗或填零。离线授权统一标为 `authorization_state="unknown"`（与显式拒绝区分）；尾部未到期退出日记为非阻断 `trailing_immature`，单股截面缺失保留为非阻断提示由引擎逐期剔除披露，真实缺表/缺因子/日期冲突明确阻断。
- **缓存计划可用与实际复用**：`rankic` MCP 因子模式先快扫核对缓存计划（`verified_sha256=false, reused=false`），待实际核验 SHA-256 与专属范围并加载后才记为实际复用（`verified_sha256=true, reused=true`）；`rankic_transfer.py` 复用同内容健康缓存时零 GET 返回 `reused=true`。
- **单次转发边界**：`research.py` 转发至 `rankic.py` / `factor_lab.py` / `selection.py` / `rankic_transfer.py`，以及 `stock-selection/scripts/entry.py` 转发至 `selection.py` / `selection_to_strategy.py` / `quant_lab.py` 时，均由底层 CLI 承担预检、产物核验与 `execution_status` 附着，上层封装不做重复预检或重复执行。

## 本地优先与两类 MCP 数据准备边界

- **无需下载优先**：已有本地逻辑长表（`--factor-file` / `--market-file`），或项目 `xyquant-data/inputs/datasets/` 已具备合规三表且因子文件已在本地（含已验证的 `download.py status` 缓存）时，直接运行 `rankic`、`lab`、`selection` 或 `export`，不要强制发起 MCP 导出或下载。
- **单因子 MCP 导出（通用通道，无 Range 断点）**：
  - **宿主动作**：用 `create_export`（单因子、明确窗口，不传私有名单）+ UUID `request_id` 创建导出（响应丢失先以原 `request_id` 查 `get_export` 避免重复导出），轮询 `get_export(job_id=...)` 至 `ready` 后调 `get_export(job_id=..., include_download=true)`，经非回显 stdin 交给 `python -B <本技能目录>/scripts/research.py rankic-transfer save --job <任务ID> --project <项目绝对路径>`（或同机 OpenCode 单次回环 `receive`）。
  - **CLI 动作与边界**：复用 `factor-download/scripts/download.py` 走 `/mcp/downloads/<id>` 整包下载并写入无凭据范围记录（`.xyquant-rankic-scope.json`）。同任务健康缓存零 GET 复用；断流 CLI 自动重试最多 2 次（共 3 次整包尝试）；返回 `grant_expired` 时由宿主仅传原 `job_id` 调 `get_export(job_id=..., include_download=true)` 刷新票据后重跑原命令（CLI 不自动换票，宿主不新建导出）；仅任务本身过期（404/410）时以新 UUID `request_id` 重新发起；收到 `permission_denied`（403）或撤权立即停止；严禁输出或落盘票据。
- **三表市场包准备（分段续传通道，`rankic`/`lab`/`selection` 不自动下载三表）**：
  - 本地缺少 `adjusted-prices`、`trading-calendar`、`listed-history` 且账户已授权时，由**宿主**先按 [回测市场包说明](../../factor-screening/references/backtest.md) 调用 `query_rankic_data(dataset="catalog")` 固定版本，以 `dataset="bundle"` 与新 UUID `request_id` 申请任务并轮询 `job_id` 至 `ready`，经非回显 stdin 传给 `python -B <插件目录>/skills/factor-screening/scripts/backtest_market_bundle.py save --project <项目绝对路径>`（或同机回环 `receive --job <任务ID> --project <项目绝对路径>`，不带 `--kind`）。
  - **CLI 动作与续传边界**：CLI 按默认 16 MiB（`XYQUANT_RANGE_MIB` 1–256）分段下载、校验整包与三表独立清单后安装至 `<项目>/xyquant-data/mcp-cache/backtest-market/<任务ID>/market-project` 并返回 `market_project`。已有健康 `market_project` 或同任务重跑时零 GET 复用（避免重复导出）；断流单次最多重试 3 次并保留已提交前缀（耗尽报 `network_error`，票据有效直接重跑原命令）；返回 `grant_expired`（票据过期或 401/410）时宿主仅用 `query_rankic_data(job_id=<原job_id>)` 刷新票据、核对版本/快照/清单/长度/SHA-256 后重跑原命令；仅任务或快照过期时重查目录并以新 UUID 重新发起（绝不跨快照拼接）；同对象有效断点可续传，身份改变或损坏前缀丢弃重取，200/416 自动回退全量；403 `permission_denied` 或撤权立即停止；CLI 不自行续 OAuth，禁止输出票据。
  - **按业务入口衔接 `market_project`**：
    - `lab run --data-spec data.json`：在 `data.json` 中将 `project` 设为回执的 `market_project`（`factor_sources` 与 `--out` 留在原项目）。
    - `rankic`（`rankic.py`）：当前入口没有独立的 `--market-project` 参数，固定读取 `--project` 下的 `xyquant-data/inputs/datasets/`、`inputs/rankic/`、`mcp-cache/factors/` 和 `results/rankic/`；若原项目自身未部署 `inputs/datasets/`，可直接以已核验的 `market_project` 作为 `--project`（并将配置放入其 `xyquant-data/inputs/rankic/`，单因子 `rankic-transfer` 也指向同一 `--project`），或使用已备齐 `inputs/datasets/` 的项目目录。

## 路由冲突

经典 RankIC 同时请求衰减或分组时使用 Lab；需要对齐经典指标时分别指定并核对各自收益端点。筛选与诊断混合时先明确顺序。只导出规则时使用现有产物或 `export`。`selection_to_strategy.py` 属于选股执行链路。来源版本冲突、逆序日期、混用数据配置和独立长表、相反的共同样本开关均停止。缺少授权域或证据时补本次有效输入，不将历史参数视作授权。

## 显式引用前次任务

`context --request current.json --previous previous.json` 支持 `lab/run`、`lab/validate` 和 `selection/evaluate`。前次 JSON 可由一次 `--resolve-only` 的 stdout 保存，也可由用户从明确指定的报告整理。当前请求的 `args` 每次显式提供当前配置、数据、冻结规范和输出等原 CLI 参数。可继承字段放进 `parameters`，不重复写进 `args`。执行时回显写 stderr，旧 CLI 的 stdout 仍是原结果。省略 `--previous` 从空上下文开始。

```json
{"operation":"lab/run","parameters":{"factor":["EP_TTM","ROE_TTM"],"pool":"csi500","start":"2025-01-02","end":"2025-03-31","obs_freq":"weekly","same_scope":true}}
```

```json
{"operation":"lab/run","parameters":{"end":"2025-02-28","same_scope":false,"buy_bps":0},"args":["--data-spec","data.json","--out","results"]}
```

显式值优先。JSON `null` 清除该 CLI 覆盖，缺省值随后由当前配置和原引擎解析；`false`、`0` 保留。Lab 按白名单继承因子 ID、公开池、日期、频率、研究口径及快照标识。样本外验证仅继承 `eval_start`、`eval_end`。配置、私有名单、冻结证据、缓存路径、任务 ID、授权、票据、收件目标每次单独校验。经典 RankIC 和筛选训练日期由本次显式提供的配置管理。
