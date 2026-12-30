# 命令与参数

使用 Python 3.10+。保留同插件内的原脚本及其 Python 依赖。使用 `python -B <entry> <操作> --help` 查看对应参数。显式指定目标后，转发参数、标准输入、输出和退出码。

| 操作 | 旧别名 / 显式别名 | 原脚本 |
| --- | --- | --- |
| `score` | `factor-synthesis`、`synthesis`、`synthesis.py` | `factor-synthesis/scripts/synthesis.py` |
| `screen` / `rank` | `factor-screening`、`screen.py` | `factor-screening/scripts/screen.py` |
| `change` | `factor-change`、`factor_change`、`factor_change.py` | `factor-change/scripts/factor_change.py` |
| `backtest` | `backtest.py` | `factor-screening/scripts/backtest.py` |
| `selection` | `factor-selection`、`selection.py` | `factor-selection/scripts/selection.py` |
| `selection-to-strategy` | `selection_to_strategy`、`selection_to_strategy.py` | `factor-selection/scripts/selection_to_strategy.py` |
| `learn` | `learn-preference`、`preference-learn`、`list-learn` | `quant-lab/scripts/quant_lab.py learn` |
| `diagnose` | `strategy-diagnose` | `quant-lab/scripts/quant_lab.py diagnose` |
| `optimize` | `strategy-optimize` | `quant-lab/scripts/quant_lab.py optimize` |
| `freeze` | `strategy-freeze` | `quant-lab/scripts/quant_lab.py freeze` |
| `evaluate` | `evaluate-frozen`、`strategy-evaluate` | `quant-lab/scripts/quant_lab.py evaluate` |
| `screen-frozen` | `frozen-screen` | `quant-lab/scripts/quant_lab.py screen` |

原引擎仍使用 `factor-download/scripts` 的缓存校验、`shared/factor_lab_data`、`shared/factor_lab_engine`、`shared/factor_selection_engine`、`shared/quant_lab`、`shared/candidate_*.py`、`shared/security_scope.py` 及插件公共数据模块。续跑依赖 `shared/entry_context.py`。快照、合成权重和回测细节分别见 [筛选](../../factor-screening/references/usage.md)、[历史定权](../../factor-synthesis/references/rankic-weights.md)、[变化](../../factor-change/references/usage.md)、[回测](../../factor-screening/references/backtest.md)。

## 直接运行

```powershell
$entry = 'plugins/xyquant/skills/stock-selection/scripts/entry.py'
$project = (Get-Location).Path
python -B $entry score --project $project --date 2025-01-23 --factor ROE_TTM --factor EP_TTM --direction ROE_TTM=descending --direction EP_TTM=descending --plan-weights
python -B $entry combine --project $project --config plugins/xyquant/skills/factor-change/examples/request.json --scoring plugins/xyquant/skills/stock-selection/examples/combined-scoring.json --out combined-example --allow-observational
```

- 实际纯得分需指定本次已校验的 `--job` 和 `--sha256`。静态筛选按 `screen plan` / `screen run` 使用本次规则、快照与任务。原 `screen replay --metadata ... --sha256 ...` 保留本地冻结摘要重放。
- `change` 的旧参数顺序是 `change --project <项目> run --config <请求> --out <新目录> --allow-observational`。五交易日窗口为 `window=trading, periods=5`。月末对月末用 `window=month_end, periods=1`，需完整交易日历。混合窗口沿用动态引擎的月末采样轴。
- `backtest` 接收原静态规则和市场输入，仍区分严格时点缓存及历史观察。冻结规则用 `selection-to-strategy run --downstream-rules ...` 或 `--rolling-manifest ...`，并指定独立评估起止日、池和 Top N，不能早于冻结规则生效期。调仓频率 `weekly`、`monthly` 等独立于因子变化窗口。回测的延迟、费用、估值及阻塞成交继续由原账本处理。
- **无需下载与回测取数分工**：本入口各子命令（含 `backtest`）均只读本地文件或既有缓存，**不直接联网**；已有严格时点 `--cache`、已核验本地因子缓存或已备齐的 `market_project` / `inputs/datasets/` 时直接运行，不要强制下载。历史观察回测缺少三表市场包时，由**宿主**按 [回测说明](../../factor-screening/references/backtest.md) 调用 `query_rankic_data`（`catalog` → `bundle` + UUID `request_id` → 轮询 `job_id`），将完整 `ready` 业务对象经非回显 stdin 交给 `factor-screening/scripts/backtest_market_bundle.py save --project <项目>`（或同机回环 `receive`，不带 `--kind`），由 **CLI** 按默认 16 MiB（`XYQUANT_RANGE_MIB` 1–256）分段续传、校验并安装返回 `market_project`；健康缓存零 GET 复用，断流自动重试最多 3 次并保留已提交前缀，`grant_expired` 仅用原 `job_id` 刷新票据不重复导出，仅任务或快照过期才以新 UUID 重新发起（绝不跨快照拼接），旧/损坏断点与 200/416 自动安全回退，403/`permission_denied` 立即停止，严禁输出或落盘票据。历史观察因子仍走通用 `factor-download`（无 Range，同任务刷新票据）。

## 静态和动态组合

`--config` 是原因子变化请求，控制数据、日期、比较池、动态规则和可选上游过滤。 `--scoring` 带 `score`、`top`，可加 `conditions`、`minimum`。沿用筛选的打分规则，最多 29 条静态条件和 1–10 个打分项。启用因子与静态条件都须在同一请求中声明。静态原值阈值须匹配已声明单位，打分生效方向须与因子定义一致。默认未写权重为等权，最低共同样本数 20。

动态变化按原比较池和对应日期轴计算。静态原始分位按该因子的过滤前有效样本计算，合成分位按过滤前正权重因子的共同有限样本计算。只有同时通过静态和动态条件且得分完整的股票进入最终 Top N。缺失与未知规则不判为通过，切点并列整组待定。

`metadata.json` 保留逐日动态命中和最终入选计数，`ranking.jsonl` 保留逐日结果、待定组、分母、前序交易日和贡献。组合为历史观察，须在每次命令显式传 `--allow-observational`。当前组合输出没有直接接入策略回测或条件收益的接口。事件研究可在 `conditional-return` 独立定义条件，或使用适配的相似度、因子变化日候选。私有名单及组合明细仅限获授权的本地目录。

## 续跑

用 `resume --previous <明确选定的任务参数.json> [--overrides <本次覆盖.json>] -- <原操作及本次参数>`。快照仅记录用户可复用的业务参数，例如：

```json
{
  "schema": "stock-selection-context-v1",
  "route": "combine",
  "parameters": {"start": "2025-01-23", "end": "2025-02-07", "as_of": "2025-02-07", "top": 2}
}
```

覆盖文件是参数对象，例如 `{"top": 3}`。更改变化窗口时完整覆盖 `rules`。设置 `null` 明确替换旧值，由原引擎校验该字段能否为空。CLI 本次显式业务选项优先，重复型选项以本次整组为准。stderr 回显来源字段及安全标量，原 stdout 不变。操作和快照版本须一致。

- `change` / `combine` 可复用日期、模式、回看起点、动态规则。 `combine` 还可复用权重、打分项、静态条件、Top N 和最低样本。每次须重新给底层配置、输出及观察许可。底层配置提供本次数据、版本和比较池，须与合并后的参数重新校验。
- `score` 可复用日期、因子、方向和定权业务参数。 `backtest` 可复用区间、频率、延迟、价格、资金费率、并列策略和截点。 `selection-to-strategy` 可复用区间、频率、Top N、延迟、资金费率、并列及打分模式。
- `screen` / `rank` 重新指定本次规则和证据，或用冻结摘要重放。固定日不回退。只有明确请求 latest 且已取得可验证的共同截面证据时使用旧引擎 latest 规划。不得从历史运行自动取最近参数。私有名单始终本地过滤，禁止根据上次许可把名单送给预览、导出、行业或其他服务。
- `learn`、`diagnose`、`optimize`、`freeze`、`evaluate`、`screen-frozen` 不使用本入口的 `resume` 快照；每次须显式提供项目内计划与输入，如需恢复失败实验或派生分支，请直接使用保留的 `quant-lab` CLI。

## 历史名单偏好学习与显式策略诊断/优化

默认选股流程不训练模型。只有用户**明确请求**“从历史推荐/自选名单做画像或偏好学习”或“诊断/优化已有选股策略”时，才通过本入口单次转发至同插件保留的 `quant-lab/scripts/quant_lab.py`，原样透传参数、标准输入输出与退出码，完整保留项目级隔离、时间分期、冻结凭据和报告屏蔽约束。

首次在新项目目录运行前，先用原脚本初始化显式项目：

```powershell
$entry = 'plugins/xyquant/skills/stock-selection/scripts/entry.py'
$lab = 'plugins/xyquant/skills/quant-lab/scripts/quant_lab.py'
python -B $lab init --project <显式项目目录>
python -B $entry learn --project <显式项目目录> --plan learn.json --experiment pref-1 --out pref-report
python -B $entry diagnose --project <显式项目目录> --plan diagnose.json --experiment diag-1 --inputs partitions.json --out diag-report
python -B $entry optimize --project <显式项目目录> --plan optimize.json --experiment opt-1 --inputs partitions.json --out opt-report
python -B $entry freeze --project <显式项目目录> --plan freeze.json --experiment frozen-1 --inputs partitions.json --out frozen-report
python -B $entry evaluate --project <显式项目目录> --plan evaluate.json --experiment eval-1 --inputs partitions.json --out eval-report
python -B $entry screen-frozen --project <显式项目目录> --plan screen.json --experiment screen-1 --inputs partitions.json --out screen-report
```

- **历史名单偏好学习（`learn`）**：仅开放名单画像（`mode: "profile"`）和历史推荐偏好（`mode: "recommendations"`，可选 `selection_status` 区分确认零推荐与覆盖未知）。默认可先做描述性画像；仅在用户明确要求拟合偏好评分并给出 `train_end` / `validation_start` 时按时间隔离拟合。明确披露“复现历史推荐偏好不等同于预测未来收益”。本入口拒绝 `mode: "target_event"`（未来收益事件/牛股挖掘），也不引导高级机器学习黑盒建模。
- **显式策略诊断与优化（`diagnose`、`optimize`、`freeze`、`evaluate`、`screen-frozen`）**：保留原策略基线、同口径费用与成交约束、负结果和失败候选。带 `split` 的开发与优化只读取 `train` / `validation` 独立分期文件；选定策略后通过 `freeze` 固化凭据，再通过 `evaluate` 在登记一次性测试窗消费记录后读取 `test` 文件；非测试期冻结筛选使用 `screen-frozen`（避免与静态筛选 `screen` 冲突）。
- 计划、分期输入、客户名单与输出报告均留在显式项目目录内；默认报告屏蔽证券代码列，仅在用户明确要求时传 `--include-securities`。

## 与相邻入口的边界

| 研究问题 | 归属入口 | 说明 |
| --- | --- | --- |
| 单因子 RankIC、IC 衰减、分组、中性化、去冗余与因子筛选 | `factor-research` | 评价因子有效性并导出冻结因子规范 |
| 当前多因子合成、静态/动态选股与加权排名 | `stock-selection`（`score`/`screen`/`change`/`combine`） | 默认基于显式规则与截面排序，不训练模型 |
| 单股技术形态、日周月择时、技术基本面联选与触发后条件收益 | `stock-timing`（含 `conditional-return`） | 基于收盘价技术信号和事件窗口收益，非净值账本 |
| 历史条件验证、对比研究、增量研究 | `quant-lab`（投资想法验证） | 验证因子/技术条件组合的历史表现、分支对比与增量 |
| 规则净值回测、历史名单偏好学习、显式策略诊断与优化 | `stock-selection`（`backtest`/`selection-to-strategy`/`learn`/`diagnose`/`optimize`/`freeze`/`evaluate`/`screen-frozen`） | 交易账本净值与成本核算；名单学习与策略优化仅在明确请求时单次转发 |
