# 筛选时间边界与规则交接

用 [筛选配置模板](../../factor-selection/examples/selection-config.json) 声明候选及类别、阈值、相关性去冗余、增量基线和划分。样本不足、空入选或样本外负表现保留在原报告。滚动筛选用 `selection rolling` 和明确的窗口配置。固定筛选用 `selection fit`、`selection evaluate` 分段运行，或用 `selection run` 执行同一套冻结与评估链路。

训练与训练内验证仅计算收益终点已成熟于 `selection_as_of` 的样本，测试期因子和价格不参与方向、权重、相关性或增量拟合。默认要求隔离期 `embargo_days >= target_horizon`。冻结规范的摘要必须通过校验，独立样本外区间应晚于训练和隔离期。复核 `candidate_audit.csv`、`incremental_log.csv`、`oos_comparison.csv`、`per_factor_oos.csv`、`frozen_spec.json` 的窗口、约束和审计记录。滚动模式再检查 `window_summary.csv` 与 `roster_stability.csv`。

优先交接已有 `downstream_rules.json`，可保留原训练及独立样本外审计。缺少下游规则时，`export --frozen-spec ...` 从校验过的公开池固定冻结规范重新生成配方，把 JSON 写到 stdout。重生成只含冻结信息，训练和样本外诊断需查原报告。私有股票池规则保留本地，不走此导出命令。滚动报告提供窗口摘要与名单稳定性。选股若需逐窗规则，应按已确定的各窗训练期单独冻结并保留各窗生效区间。下游由 `stock-selection` 决定何时加载证据、应用合成配方或运行策略。

`selection.py` 与 `selection_to_strategy.py` 在保持物理隔离的前提下于计算前执行只读离线预检（拟合期仅检 `<= selection_as_of`、样本外仅在冻结校验通过后检测试窗）并对当次产物目录执行防旧核验，输出向后兼容 `execution_status`。空入选（`empty_selection`）或样本外无有效结果均如实标注 `no_result` 而不伪造规则。经 `stock-selection/scripts/entry.py` 或 `factor-research/scripts/research.py` 转发调用时，仅由底层脚本执行一次预检与状态核验，避免重复执行。
