---
name: factor-research
description: 评价和比较因子，计算 RankIC、IC 衰减和分组结果，比较中性化口径，筛选、去冗余并检验增量，冻结规则后独立验证样本外表现，向选股交接规则。
---

# 因子研究

根据目标选用下表的命令。主命令为 `python -B <本技能目录>/scripts/research.py`。需求和本地输入明确时直接执行，交付实际状态、报告路径和适用范围。

| 用户需求 | 子命令 |
|---|---|
| 单因子经典 RankIC | `rankic` |
| 批量比较、共同样本、IC 衰减、分组、中性化、滚动 IC | `lab run` |
| 因子筛选、去冗余、相对基线的增量检验并冻结 | `selection fit` |
| 固定窗口单次执行训练与冻结后的样本外比较 | `selection run` |
| 用已有冻结规范验证独立样本外 | `selection evaluate` |
| 滚动窗口筛选与样本外验证 | `selection rolling` |
| 只导出规则给选股 | 交付已有 `downstream_rules.json`，或执行 `export --frozen-spec <冻结规范>` |
| 按规则选股票、净值回测、历史名单偏好学习或显式策略诊断与优化 | 交给 `stock-selection` |
| 历史条件验证、对比研究或增量研究（验证投资想法） | 交给 `quant-lab`（投资想法验证） |
| 单股技术信号、日周月择时或触发后条件收益观察 | 交给 `stock-timing` |

`route --query <需求>` 可辅助判断操作，执行前仍须核对参数与本地输入。兼容别名为 `factor-rankic`、`factor-lab`、`factor-selection`。原命令参数、退出码、结果位置及摘要沿用各引擎。按需阅读 [执行、重放与多轮参数](references/usage.md) 和 [筛选时间边界与规则交接](references/selection.md)。

核对因子身份、观测日期、频率、股票池、快照和数据授权。无唯一因子、窗口含义不清、版本或权限冲突时停止并请用户补充。使用前次任务必须有明确引用。只继承白名单业务字段，回显非敏感的继承与覆盖结果。自定义或私有股票名单留在项目内，向外部服务取因子时不得将名单作为请求参数。本地已有合规因子和三表市场数据时直接离线执行，无需强制下载；需从 MCP 准备单因子导出或三表市场包时按 [执行、重放与多轮参数](references/usage.md) 明确宿主与 CLI 分工。

所有正式命令与封装终止路径在保留原有字段和退出码的同时，附加向后兼容的 `execution_status`（含计算前离线数据预检 `preflight`、缓存复用回执 `cache_reuse` 与当次产物防旧核验 `artifacts`）。离线预检无法确认在线授权时标为 `authorization_state="unknown"`（不误判拒绝、不据此跨账号复用），正常尾部未成熟与真实数据缺口分离披露，绝不擅自缩期或填零。`research.py` 转发至底层引擎时仅做轻量参数与冲突校验，与 `stock-selection` 保持单次转发边界，避免重复预检或重复执行。
