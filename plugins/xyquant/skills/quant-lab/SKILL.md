---
name: quant-lab
description: 在 XYQuant 本地项目内进行条件验证、对比研究与增量研究。仅在用户明确要求在条件池内寻找改善未来收益的特征时使用 explore。支持同池同日期同期限对照及旧版量化研究室命令。
---

# 投资想法验证

由当前宿主把用户投资想法整理为结构化单轮规范 JSON。先确认研究模式、显式项目、获授权的本地数据源、截至日 `as_of`、起止区间 `start`/`end`、股票池、信号频率、持有期、条件比较符与阈值（含分位方向）。任一关键参数缺失或存在歧义时先向用户明确澄清，不静默猜测。

| 用户意图（默认三模式） | 命令与模式 | 核心对照（同池、同日期、同期限） |
| --- | --- | --- |
| 条件验证：检验单个条件 A 是否跑赢同期股票池 | `idea --mode condition` | `A` 对同期 `pool`（`A_minus_pool`）及可选同行业近市值匹配 `matched_spread` |
| 对比研究：横向比较想法 A 与想法 B 孰优 | `idea --mode compare` | `A` 对 `B`（`A_minus_B`）、各自对 `pool` 及可选 `A_vs_B_matched_spread` |
| 增量研究：在条件 A 上叠加 B（A+B）是否带来增量 | `idea --mode incremental` | `A+B` 对 `A`（`AB_minus_A`）、`AB_minus_A_only`、`interaction` 及可选 `incremental_matched_spread` |

仅当用户明确要求「在满足 A 的股票中，寻找哪类或哪些 B 特征与更高的未来 N 日收益相关」时，使用第四模式 `idea --mode explore`。用户给定单条 B 规则并询问是否带来增量时，使用 `incremental`。探索按固定 A 池对用户指定的 B 候选分组，并在同日、同期、同口径有效样本内比较收益；详见 [特征探索与合成示例](references/explore.md)。

## 单轮护栏与分工边界

- **默认单轮，不自动扩展**：验证只运行用户给定的想法。探索只展开用户明确选定的候选类别、特征和配对范围。禁止自动扩题、阈值扫描、自动换股票池、参数网格寻优、训练学习、交易推荐或策略回测。多轮修改从上轮确认的规范复制，仅改用户指定字段；保留此前的本地报告和配置记录。
- **探索参数先确认**：显式固定 A 池及条件阈值和方向、B 特征类别或具体项、起止日和截止日、频率、入场滞后和持有期、数据模式、授权本地来源。关键口径含糊时先澄清。双特征配对或有限自动配对须明确授权。缺少 B 候选时先询问用户想探索哪类特征。
- **职责划界**：名单学习、推荐偏好建模、显式策略诊断与优化、策略冻结及样本外回测请转 `stock-selection`（智能选股）。
- **严格时点，缺证据不降级**：因子与行业以 `available_date` 为准，绝不用观察日替代披露日；缺失披露证据、历史池覆盖未知或启用匹配却缺行业/市值表时明确报错或计入缺失。探索仅在用户明确选用 `historical_observation` 时允许使用经声明的归档观察口径，报告须标明该口径。缺失及未成熟收益保留为空。
- **可选匹配、去重敏感性与风险**：支持可选同行业近市值匹配（`matching`），默认输出事件去重敏感性（`edge`、`non_overlap` 及可选 `cooldown`）与样本量、缺口、集中度、持有期最大不利波动及滚动窗稳定性风险标记。
- **本地输出与脱敏**：通过 `scripts/quant_lab.py idea` 执行，输出离线 HTML、Excel、JSON 与 CSV 报告包。**本入口严格离线运行，不直接联网、不发起 MCP 下载或换票**；已有本地 CSV/Parquet 输入表或已核验本地扁平三表时直接运行，**不要强制下载**。需要独立准备三表市场包时见 [三模式用法、合成样例与兼容说明](references/usage.md)。默认屏蔽证券代码、凭据、链接与本地路径；仅在用户明确授权时加 `--include-securities`，报告始终留在本地项目内。
- **统一执行状态与计算前预检**：实际运行命令保留原有退出码（`0`/`2`）与顶层 JSON 字段，并附加向后兼容 `execution_status`（含只读离线预检 `preflight` 与当次报告目录防旧核验 `artifacts`）。当描述性对比成功但共同有效日不足以做统计推断（`insufficient_dates`）时，旧 `status` 维持 `reported`（退出码 `0`），`execution_status` 明确呈现 `partial_success`（`descriptive_observation` 成功、`statistical_inference` 为 `insufficient_data`）。严格时点过滤掉的未来修订与单股缺失按提示披露而不误报阻断；旧版分期计划仅做元数据阶段隔离预检，保持测试分期延迟加载且登记前不接触测试文件。
- **高级与旧命令显式兼容**：原有 15 个量化研究室命令（`init`、`validate`、`plan`、`run`、`hypothesis`、`learn`、`diagnose`、`optimize`、`freeze`、`evaluate`、`screen`、`resume`、`branch`、`compare`、`report`）完整保留，仅在用户显式要求旧流程或项目账本时使用。参见[三模式用法、合成样例与兼容说明](references/usage.md)，并安装本 Skill 的 `requirements.txt`。
