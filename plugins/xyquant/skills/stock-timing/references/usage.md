# 个股择时命令与输入

## 复制示例

在插件仓库根目录运行以下 PowerShell 命令。`$demo` 应为新目录。示例中的价格、基本面和证券记录为合成数据。

```powershell
$skill = 'plugins/xyquant/skills/stock-timing'
$demo = 'timing-demo'
Copy-Item -Recurse -LiteralPath "$skill/examples" -Destination $demo
python -B "$skill/scripts/entry.py" diagnose --project $demo --config diagnose.json --out diagnosis
python -B "$skill/scripts/entry.py" multi-period --project $demo --config diagnose.json --out periods
python -B "$skill/scripts/entry.py" scan --project $demo --config scan.json --out scan
python -B "$skill/scripts/entry.py" combine --project $demo --config combine.json --out joint
python -B "$skill/scripts/entry.py" validate --project $demo --config validate.json --out events
```

例中 2024-02-08 提前收周。其后一条排定的交易日位于下一周，当天周线可确认。联选命中 `000001.SZ`，2 月 19 日收盘开始评价，1 日收益为 10%，3 日期限在本次评价截止时仍未成熟。术语和输出详情见[示例配置](../examples/validate.json)。

安装目录中可从 `stock-timing` 技能下找到 `scripts/entry.py` 和 `examples/`。运行环境依赖见 `requirements.txt`。此处的 `--project` 是数据和输出根目录，配置、输入文件和输出都用根内相对路径。输出要求新目录。数据使用本地获授权文件，命令不请求网络或交易接口。

## 日期、价格和指标

- `as_of` 使用 `YYYY-MM-DD`，表示该日收盘后视角。`codes` 是保留前导零的股票代码数组，诊断和多周期须恰好指定一只。默认扫描输入中观察到的股票。通过 `source.start` 限制数据期时，须留足指标预热期。
- `source` 可用相对文件路径或 `{ "kind": "adjusted_close", "path": "prices.parquet" }`。表包含 `date,stock_code,adj_close`，或使用 `close` 并声明 `scale`。本地已准备 RankIC 三表扁平数据可用 `{ "kind": "rankic", "path": "." }`（或指向项目内相对路径的已核验 `market-project` 目录）。
- **无需下载优先与可选三表准备**：`entry.py` 严格离线运行，不请求网络或刷新票据。用户已有本地 CSV/Parquet 收盘价、RTN_1D 文件或项目 `xyquant-data/inputs/datasets/` 已具备三表时，直接运行择时命令，**不要强制发起 MCP 下载**。仅在本地缺三表且账户有授权时，先由**宿主**按 [回测市场包说明](../../factor-screening/references/backtest.md) 调用 `query_rankic_data`（`catalog` → `bundle` + UUID `request_id` → 轮询 `job_id`），将完整 `ready` 对象经非回显 stdin 传给 `python -B <插件目录>/skills/factor-screening/scripts/backtest_market_bundle.py save --project <项目绝对路径>`（或同机回环 `receive --job <任务ID> --project <项目绝对路径>`，不带 `--kind`），由 **CLI** 按 16 MiB 默认分段（`XYQUANT_RANGE_MIB` 1–256）校验安装并复用完整续传边界（健康缓存零 GET 复用避免重复导出、断流最多重试 3 次并保留已提交前缀、`grant_expired` 同任务仅传 `job_id` 刷新票据、仅快照/任务过期才用新 UUID 重新发起且绝不跨快照拼接、旧/损坏断点与 200/416 自动回退、403/`permission_denied` 立即停止、严禁输出或落盘票据）。收到 `ready` 后，在择时配置中设 `"source": {"kind": "rankic", "path": "xyquant-data/mcp-cache/backtest-market/<任务ID>/market-project"}` 即可消费（该目录自带复权收盘、日历与在市表；联选所需的带 `available_at` 因子表和历史名单仍需单独提供合规本地文件）。
- RTN_1D 用 `{ "kind": "rtn_1d", "path": "rtn.csv" }`。收益用小数，归一收盘价格每段以 1 作锚，遇缺口重启。该序列不携带真实绝对价格。无上市状态且没有显式有效标志时，零收益视为不可确认。可用 `source.listed` 指定逐股逐日上市表。
- `calendar` 是单列 `date` 的 CSV 或 Parquet。通用文件要有日历，可通过顶层或价格来源配置。显式日历可覆盖到下一周期首个交易日用于提前收周或收月确认，行情和因子仍截在 `as_of`。日历只覆盖旧截面时以 `calendar_coverage_limited` 显示，日期仍回显实际截面。价格输入出现日历之外的当期交易日时应更新日历。若托管日历截至当前周期且无提前结算依据，可显式给完整日历。
- 指标包括 SMA、EMA、MACD、RSI、BOLL、BIAS、ROC、回撤、趋势、突破和均线交叉。用 `indicator_config` 设置窗口，例如 `{ "breakout_window": 20, "ma_windows": [5, 20, 60] }`。历史不足和缺口会使部分指标为空。RSI、BIAS 和 ROC 用百分数，回撤和事件收益用小数。

## 规则、联选和历史验证

- `rules.conditions` 支持 `compare`（`left`、`op`、`right` 或 `value`）和 `cross`（`left`、`direction` 为 `up` / `down`，配 `right` 或 `value`）。`prior_high` 已排除当日。布尔信号可与数值 `1` 比较。`rules.match` 默认 `all`，扫描另支持 `any`。`rules.mode` 为 `observe` 时展示 `matched`，候选表保持为空。
- `rules.pool.stock_codes` 可限定任务池。分位分母取任务池内当日有可用因子值的股票。提供挂牌史时，明确未挂牌和挂牌状态未知者从分母排除，报告分别标记 `not_listed` 和 `unknown_listing_status`。已挂牌但缺价者的可用因子仍进分母，其技术信号保留待定。`codes` 进一步限制输入范围，截面排名须覆盖预期任务池。观察模式与选择结果均标为历史观察。
- `rule_timeframes` 可选 `W`、`M` 用于跨周期扫描和历史规则。引用 `w_close`、`w_ma_20` 或 `m_rsi_14` 等字段。周期只在完成日接入，择时引擎从该收盘起按连续有效观测向后沿用。CSV 里的周期原始列仅在完成日记录，逐行结果和条件状态见 `matched`、`status`、`reason`。
- `combine` 使用 `all`，同时包含技术条件和 `percentile` 或 `previous_list`。`factors` 是 CSV 或 Parquet 相对路径，包含 `date,stock_code,available_at` 和因子列。`available_at` 用无时区本地时间，例如 `2024-02-08T13:00:00`。只有截至评价日 15:00 已声明可用的当日观测参与计算，空缺不跨日填充。分位在 0–100 之间，`min_count` 控制最小分母。因子可用时点和历史版本由输入方佐证。
- 名单条件用 `{ "kind": "previous_list" }`，另在顶层提供 `previous_list` 对象，含 `date`、`stock_codes` 和 `available_at`。名单日期之后且可用时点已到才参与判断，支持显式空名单。
- `validate` 还需 `start`，可给 `end`（默认 `as_of`）。可选 `horizons`、`trigger`（`every`、`edge`、`first`）、`cooldown`、`overlap`（`allow`、`drop`）及样本外划分 `oos_start`。事件按次交易日收盘入场，再过 h 个交易日收盘退出。未成熟、缺入场价、缺退出价和中间路径缺价分别保留。可通过 `benchmark` 对象的 `source`、`code` 指定同窗口基准；缺基准值的事件不计入配对超额。结果不包含交易成本或盈亏可实现性的证明。

## 原条件收益转发

使用原 `conditional-return` 的配置规则、项目数据和输出格式。例如项目包含已准备的示例数据时，可从仓库根运行：

```powershell
python -B plugins/xyquant/skills/stock-timing/scripts/entry.py conditional-return --project . --config plugins/xyquant/skills/conditional-return/examples/float-cap-observation.json --out timing-legacy-demo
```

原入口配置和输入表说明在[原条件收益用法](../../conditional-return/references/usage.md)，保留的 `parse` 和 `run` 见[兼容命令](../../conditional-return/references/legacy-entry.md)。新择时报告的 `candidates.csv` 是观察输出，直接使用 `validate` 重算择时条件所触发的历史事件。
