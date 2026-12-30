---
name: stock-research
description: 研究单只 A 股，支持画像、持仓诊断、完整研究、原榜追溯、单日与历史相似股和指定同行对照。
---

# 个股研究

按意图调用本目录的 `scripts/entry.py`。意图和参数唯一时直接执行。有多个精确标的候选、日期或版本冲突、权限不明时停止，列明待确认项。

| 用户意图 | 入口 | 按需阅读 |
| --- | --- | --- |
| 做个股深度画像，查市场及申万同行排名、融资余额 | `profile`，泛称「研究这只股」的默认路线 | [画像流程](references/usage.md)、[数据契约](references/data-contract.md) |
| 查四因子持有判断、预置策略持仓、公司公告和新闻 | `diagnosis` | [持仓](references/holdings.md)、[新闻](references/news.md) |
| 同时要画像与诊断 | `research`，兼容 `full` | [完整研究](references/usage.md) |
| 解释某只股票为何入榜、位于榜单边界 | `trace`，提供原榜与摘要 | [原榜追溯](references/data-contract.md#5-上游-factor-screening-冻结追溯) |
| 找指定交易日的相似股 | `daily`，配置使用 `snapshot` | [相似度配置](../stock-similarity/references/usage.md) |
| 在历史区间逐日找相似股 | `history`，配置使用 `daily` 并提供交易日历 | [相似度配置](../stock-similarity/references/usage.md) |
| 横向看我指定的几只同行，比较因子差异与原榜分数 | `compare`，输入已完成且授权可用的相似度报告 | [同行对照](references/entry.md#同行对照) |

[命令示例、多轮参数与兼容入口](references/entry.md)。仅在当前对话明确引用前次任务时使用 `context`。本轮显式输入优先，变更后先回显有效业务参数，再执行。

- 明确日使用该日数据，缺失如实披露。画像 `latest` 依已有日期与覆盖证据确定。完整研究复用本地数据，只有明确要求时才发起重型归因取数、历史相似度、批量异动或条件收益任务。单标的融资和新闻查询须有对应需求及授权。仅做 `profile`/`trace` 或本地已有合规缓存、以及 `daily`/`history`/`compare` 离线操作时，不要强制发起预置持仓或因子下载。
- 截面因子和行业快照使用无代码筛选的授权查询（省略 `codes` 或传 `codes=[]`）。私有名单与私有结果仅留本地。因子整包下载与预置持仓分段续传、同任务换票、快照过期重建及不输出票据边界均按 [可信交接](references/host-transfer.md) 执行。
- 原榜追溯保留原分母、名次、分数和同分边界。同行对照读取同一报告的原分母和分项。相似度报告按观察性重建解释。
- 如需在授权相似股候选上继续查 EP5 异动，交给 `stock-selection`，再将其候选交 `stock-timing` 的 `conditional-return`。保持证券范围、观察日轴、校验摘要和观察性标记。
- 本入口聚焦单股画像、持仓诊断、原榜追溯与相似股对照：批量当前选股、净值回测、历史名单偏好学习或显式策略诊断优化交 `stock-selection`；因子 RankIC 与筛选交 `factor-research`；技术信号与触发后条件收益交 `stock-timing`；历史条件验证、对比研究与增量研究交 `quant-lab`（投资想法验证）。
- **RC15 执行状态、离线预检与缓存复用**：`profile`/`diagnosis`/`research`/`trace`/`compare` 及 `daily`/`history` 均保持原命令与退出码不变，并向后兼容输出 `execution_status`（区分 `success`、`partial_success`、`insufficient_data`、`no_result`、`failed` 与当次产物核验）。`diagnosis` 仅因子缺口而持仓成功时返回 `partial_success` 并分项披露；多日或无范围标记的缓存不能直接用于同日全截面诊断或相似股匹配，范围不符时给出明确原因且不自动下载。
