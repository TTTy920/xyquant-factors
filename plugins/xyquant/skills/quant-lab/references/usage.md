# 投资想法验证（quant-lab）本地用法与兼容说明

需要 Python 3.10+。用插件内 `skills/quant-lab/requirements.txt` 安装依赖。以下命令中的 `--project` 是用户明确授权的本地目录，配置、输入与报告均位于该项目内。

## 1. 默认三模式快速复跑（单轮直出，无需 init）

在 PowerShell 中将 `$Plugin` 指向插件目录 `plugins/xyquant`，或便携包内的 `xyquant` 目录。使用尚未存在的演示目录：

```powershell
$Skill = Join-Path $Plugin 'skills/quant-lab'
$Entry = Join-Path $Skill 'scripts/quant_lab.py'
$Demo = 'idea-demo'
Copy-Item -Recurse -LiteralPath (Join-Path $Skill 'examples') -Destination $Demo

# 仅校验参数与单轮护栏（不写报告）
python -I -B -X utf8 $Entry idea --project $Demo --spec idea_condition.json --validate-only

# 1) 条件验证（A 对同期股票池）
python -I -B -X utf8 $Entry idea --project $Demo --spec idea_condition.json --out out-condition

# 2) 对比研究（A 对 B，含同行业近市值匹配）
python -I -B -X utf8 $Entry idea --project $Demo --spec idea_compare.json --out out-compare

# 3) 增量研究（A 与 A+B 增量，含同行业近市值匹配与去重敏感性）
python -I -B -X utf8 $Entry idea --project $Demo --spec idea_incremental.json --out out-incremental
```

上述样例均为合成数据：
- `idea_condition.json`：6 月 24 日条件 A（`000001.SZ`）次日收盘买入、持有 1 日收益为 −10%，同期池均值 0%，`A_minus_pool` 为 −10%；无披露日的 `000003.SZ` 计入条件缺失；6 月 25 日收益未成熟留空；`edge` 去重剔除 6 月 25 日重复触发。
- `idea_compare.json`：同池同日同期限下，条件 A（−10%）对比条件 B（+10%），`A_minus_B` 为 −20%，同行业近市值配对 `A_vs_B_matched_spread` 同为 −20%。
- `idea_incremental.json`：在基础条件 A（`QUALITY_SCORE >= 0.3`，均值 0%）上叠加条件 B（`DEMO_SIGNAL >= 1`），`AB_minus_A` 为 −10%，`AB_minus_A_only` 与同行业近市值配对 `incremental_matched_spread` 均为 −20%，负结果如实披露。

## 2. 三模式参数规范与单轮护栏

`scripts/quant_lab.py idea` 接受项目内 `--spec <idea.json>`，可选 `--mode {condition,compare,incremental}`、`--inputs <sources.json>`、`--out <新目录>`、`--include-securities`、`--validate-only`。

- **必填字段**（缺失或歧义将返回 `status: "clarification_needed"` 与 `clarifications` 清单，退出码 `2`，不创建输出目录）：
  - `mode`：`condition` | `compare` | `incremental`（若同时传 `--mode`，两者必须一致）
  - `as_of`、`start`、`end`：`YYYY-MM-DD`，严格要求 `start <= end <= as_of`（不静默截断）
  - `frequency`：`monthly` | `daily`
  - `horizons`：正整数交易日列表，例如 `[5, 20]`
  - `conditions`：`condition` 模式仅允许 `{"A": ...}`；`compare` / `incremental` 必须同时提供 `{"A": ..., "B": ...}`
  - 条件内必须显式指定 `factor` 或 `technical` 二选一、比较符 `op`（`gt`/`ge`/`lt`/`le`/`eq`/`ne`/`between`）、单阈值 `threshold`（`between` 为 `[low, high]`）；使用 `rank` / `change_rank` / `rank_change` 时必须显式提供 `rank_direction`（`high` | `low`）；使用技术指标或变化类变换时必须显式提供正整数 `lookback`
  - 数据源须通过 `spec.sources` 或 `--inputs` 二选一显式提供，且必须显式声明 `universe`（如历史成分表或 `{"listed": true}`）
- **可选增强项**：
  - `combine`：仅 `incremental` 可用，默认 `"all"`（`A & B`），可显式指定 `"any"`（`A | B`）
  - `matching`：可选行业市值匹配对象 `{"cap_factor": "...", "max_cap_ratio": 1.5, "max_age_days": 0}`；启用时必须提供含 `available_date` 的 `industries` 表与对应市值因子，缺失直接报错不降级
  - `dedup`：事件去重敏感性，默认 `{"enabled": true, "modes": ["edge", "non_overlap"], "cooldown_sessions": 0}`；可选追加 `"cooldown"` 并指定正整数 `cooldown_sessions`，或设 `enabled: false` 关闭
  - `return_clip`、`calendar_through`、`statistics`（`min_dates`、`alpha`、`hac_lags`）、`stability`（`window_dates`、`min_windows`）
- **单轮护栏（代码层显式拒绝）**：
  - 禁止顶层字段：`parameter_grid`、`search_space`、`auto_expand`、`expand_ideas`、`sweep`、`grid`、`optimize`、`train`、`learn`、`backtest`、`recommend`、`recommendation`、`strategy`、`steps`、`split`、`sources.partitions`
  - 禁止条件内字段：`thresholds`、`groups`、`factors`、`candidates`、`grid`、`sweep`、`auto_tune`、`pool_override`、`universe_override`
  - 名单学习、策略诊断优化、冻结与样本外回测请转 `stock-selection`（智能选股），或显式调用下文保留的旧命令

## 3. 输入表口径与严格时点约束

| 表 | 必填列 | 说明 |
| --- | --- | --- |
| `calendar` | `date` | 实际交易日历（YYYY-MM-DD） |
| `prices` | `date, stock_code, adj_close, listed` | 复权收盘价与历史在市标记 |
| `universe` | `date, stock_code` | 历史股票池（或显式 `{"listed": true}`） |
| `universe_status`（可选） | `date, known` | 若任一信号日 `known=false` 或空值，严格拒绝不降级 |
| `factors`（条件含因子或启用匹配时必填） | `date, stock_code, factor, value, available_date` | 观察日与披露日分开维护，缺 `available_date` 排除并披露 |
| `industries`（启用匹配时必填） | `date, stock_code, industry, available_date` | 行业分类须含严格时点 `available_date` |

### 峰值回调（`pullback`）口径

在条件中，`{"technical":"pullback","lookback":3,"op":"between","threshold":[-0.10,-0.05]}` 表示以信号日为窗口最后一天，使用连续三个交易日的复权收盘价。回调为信号日收盘除以这三个收盘价中的最高值再减 1，区间包含两端点。窗口缺价或不足三日时标为条件缺失，窗口外峰值不参与计算。

### 可选：托管三表（`market: "managed"`）与独立准备边界

- **无需下载优先**：`quant_lab.py` 全程离线，不联网也不刷新票据。用户已有本地 `calendar`/`prices`/`factors`/`universe`/`industries` 文件或项目 `xyquant-data/inputs/datasets/` 已具备合规三表时直接运行，**不要强制发起 MCP 下载**。
- **独立准备三表市场包（仅本地缺三表且账户有授权时）**：由**宿主**按 `stock-selection` 回测市场包流程（同插件 `factor-screening/references/backtest.md`）调用 `query_rankic_data`（`catalog` → `bundle` + UUID `request_id` → 轮询 `job_id`），将完整 `ready` 业务对象经非回显 stdin 传给 `python -B <插件目录>/skills/factor-screening/scripts/backtest_market_bundle.py save --project <项目绝对路径>`（或同机回环 `receive --job <任务ID> --project <项目绝对路径>`，不带 `--kind`），由 **CLI** 执行 16 MiB 默认分段续传与清单校验（健康缓存零 GET 复用避免重复导出、断流最多重试 3 次并保留已提交前缀、`grant_expired` 同任务仅传 `job_id` 刷新票据、仅快照/任务过期才用新 UUID 重新发起且绝不跨快照拼接、旧/损坏断点与 200/416 自动回退、403/`permission_denied` 立即停止、严禁输出或落盘票据）。
- **按真实接口衔接**：
  - 当项目根目录 `<项目>/xyquant-data/inputs/datasets/` 已具备三表时，在 `sources` 中配置 `"market": "managed"`、`"start": "YYYY-MM-DD"`（`sources.project` 默认 `"."`），可与项目内带 `available_date` 的 `factors`、`universe`、`industries` 同时读取。
  - 当三表来自 `backtest_market_bundle.py` 回执的 `market_project`（`<项目>/xyquant-data/mcp-cache/backtest-market/<任务ID>/market-project`）时，由于 `quant_lab` 要求 `sources` 内所有相对路径均位于 `sources.project` 目录内，纯技术指标且以历史在市为池（`"universe": {"listed": true}`）的想法可直接配置 `"sources": {"project": "xyquant-data/mcp-cache/backtest-market/<任务ID>/market-project", "market": "managed", "start": "YYYY-MM-DD", "universe": {"listed": true}}`；若同时需要其他本地因子/行业/自定义池表，需将这些输入与三表放在同一 `sources.project` 根下（或在项目 `xyquant-data/inputs/datasets/` 备齐三表）。三表不提供带 `available_date` 的因子或行业表，也不替代归因基础包。

## 4. 报告包结构与脱敏边界

每次运行的 `--out` 须为项目内尚未存在的目录，且上级目录已存在。目录输出 `report.html`、`report.xlsx`、`report.json`、`summary.csv`、`tables.csv` 和编号明细 CSV（`table-NNN.csv`）。

- `summary` 含 `schema_version`（`"idea-v1"`）、`mode`、`mode_label`、`primary_contrast`、`alignment`（同池同日期同期限标记）、`guardrails`（单轮护栏声明）、`headline`、`coverage`、`matching_summary`、`dedup_summary`、`risk_flags` 与 `input_audit`。
- CLI stdout 保留原有键（`command`、`status`、`mode`、`report`、`error`、`clarifications`）与退出码（`0`/`2`），并在实际运行与错误路径附加向后兼容 `execution_status`（`--validate-only` 保持最小兼容返回）。`execution_status` 包含计算前离线预检摘要（`preflight`，标注 `available_range`、离线 `authorization_state="unknown"` 及正常尾部未成熟与真实缺口区分）与当次报告产物核验（`artifacts`）。当 `headline` 存在 `stat_status="insufficient_dates"` 时，`execution_status.status` 为 `partial_success`（分项呈现 `descriptive_observation` 与 `statistical_inference`）；规则命中为零时为 `no_result`；缺失 `available_date` 列或 `universe_status.known=false` 等严格时点失败记为失败并附带报告。
- 核心表包括：`headline`、`periods`、`contrasts`、`statistics`（日期加权 Newey-West Bartlett HAC 与 Holm 多重校正）、`annual`、`annual_contrasts`、`dedup_sensitivity`、`risk_summary`、`risk_flags`、`signals`、`observations`，以及启用匹配时的 `matches` 与 `matching_diagnostics`。
- 缺失值与未成熟收益在 JSON 中为 `null`，在 CSV/Excel 中为空，绝不用 0 代填。默认报告屏蔽证券代码、凭据、链接与本地路径；仅在明确授权后使用 `--include-securities` 导出本地具名明细。

## 5. 高级与旧版命令显式兼容

为兼容既有脚本与项目账本，原有 15 个命令完整保留且行为不变：
`init`、`validate`、`plan`、`run`、`hypothesis`、`learn`、`diagnose`、`optimize`、`freeze`、`evaluate`、`screen`、`resume`、`branch`、`compare`、`report`。

### 复跑旧版合成命题账本示例

```powershell
$Skill = Join-Path $Plugin 'skills/quant-lab'
$Entry = Join-Path $Skill 'scripts/quant_lab.py'
$Demo = 'quant-lab-legacy-demo'
Copy-Item -Recurse -LiteralPath (Join-Path $Skill 'examples') -Destination $Demo
python -I -B -X utf8 $Entry init --project $Demo
python -I -B -X utf8 $Entry validate --project $Demo --plan hypothesis.json
python -I -B -X utf8 $Entry hypothesis --project $Demo --plan hypothesis.json --experiment demo --out study
python -I -B -X utf8 $Entry branch --project $Demo --plan hypothesis.json --experiment demo-branch --parent demo
python -I -B -X utf8 $Entry run --project $Demo --experiment demo-branch --out branch-study
python -I -B -X utf8 $Entry compare --project $Demo --left demo --right demo-branch --out comparison
python -I -B -X utf8 $Entry report --project $Demo --experiment demo --out audit
```

### 旧版分期防泄漏与账本说明

- `plan` / `run` / `branch` / `resume` / `compare` / `report` 继续维护项目内不可覆盖实验记录、阶段指纹校验与一次性测试窗消费登记。
- 带 `split` 的旧计划须用 `--inputs` 提供独立 `train`、`validation`、`test` 文件；开发阶段仅读取开发期文件，完成冻结校验、静态检查并登记测试窗消费记录后才读取测试期文件。
- 旧版 `learn` 推荐偏好模式继续支持可选 `selection_status` 表（`date, known`）；新任务中名单学习、策略诊断与优化请优先使用 `stock-selection`。
