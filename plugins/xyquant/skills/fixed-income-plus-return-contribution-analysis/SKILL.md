---
name: fixed-income-plus-return-contribution-analysis
description: 基于利润表口径，查询、筛选、比较既有固收+基金股债收益贡献，研究基金经理期末快照关联产品，并按需生成历史统计、图表、Excel底稿与离线HTML研究输出。不重算收益归因或评价经理能力。
---

# 基于利润表的固收+基金收益拆分

面向FOF等机构的本地研究服务。只使用授权数据，通过 XYQuant MCP 获取原始工作簿，在本地运行原版建库、查询、统计及交付程序；不调用独立外部模型API，不向服务器上传用户研究结果。当前临时研究范围保留原四类、全部3117个份额代码；不称严格筛选的固收+池。

## 首次使用与数据更新

先读[业务规则](references/business_rules.md)、[查询与多轮契约](references/query_rules.md)。先确认当前会话可访问的数据源与用户已有授权，不假设跨会话记忆。

用户明确指定已有授权数据库或Excel时按下列原版流程处理；否则先按 [XYQuant取数](references/mcp-data.md) 下载当前授权工作簿。MCP只提供原始Excel，不执行筛选、排名、统计或报告。所有Python命令使用 `python -X utf8` 运行。

- 已有授权SQLite：直接用`query.py --request '{"action":"metadata"}'`读取可信版本、最新收益期和最新经理快照。没有必要重新建库。
- 只有授权Excel：若当前任务已授权本地处理和初始化，直接用`bootstrap.py --mode initialize --authorize-build`初始化；不要重复索要已给出的授权。只有读取权限、没有初始化授权时才说明缺少何种授权。
- 更新数据：用`bootstrap.py --mode update --previous-db ...`构建新的候选库，核验源哈希、样本数量及元信息；保留旧库，不自动激活候选版本。样本量变化须审核配置，当前期望3117代码不自动放宽。
- 无可访问数据源：提示配置授权数据库或Excel路径，不用外部数据补齐。

默认最新收益期取metadata.latest_contribution_period；默认最新经理快照取metadata.latest_manager_snapshot。不得在提示词或查询脚本写死日期，不把缺失的最新经理回退成上一位经理。

## 查询工作流程

1. 将用户问题转为显式JSON；完整代码／六位代码始终为文本。用identify解析名称，多个候选要澄清。单说“资本利得”且无资产端上下文时询问股票端或债券端，或明确分别展示两项。字段见[字典](references/data_dictionary.md)。
2. 单期未指定日期时使用可信元信息的默认期，并在回答写明实际日期；历史用全部实际期或明确范围。经理按[期末快照匹配规则](references/manager_matching.md)，不是实时任职或个人历史业绩。
3. 所有数值来自工具。成立前排除研究计算；成立后FALSE不可用，短横线缺失；有限数值0及极端贡献保留。单指标不要求其他五项齐全。阈值5%传0.05，差值为百分点。参数错误不得解释成零结果。
4. 多轮操作分别指定名单范围与指标意图。用户说“这些基金”时用select_from_last确认名单，再用query_selected；重新找基金用rescreen。
5. **排序意图必须显式更新sort_metric**：可以直接传新sort_metric，或声明metric_intent=change_sort并只给一个metrics。仅补展示字段用display_only，保留旧排序；只改筛选用filters，可声明filter_only。metrics变动不必然改变排序。用户只说“换成债券”而不能确定展示还是排序时，先澄清，不自行选择。接口会对继承排序的歧义变更返回澄清错误。
6. 按[解释边界](references/interpretation_rules.md)和[输出规范](references/output_specification.md)回答：简单问题仍用对话及表格。只在客户需要研究页面或底稿时调用export.py。可选HTML只呈现本次JSON，不是数据库浏览器，不开发Word。

## 确定性研究证据

所有最大／最小、均值、样本标准差、正负及原始零数量、变化幅度，必须引用工具输出，不凭百分比展示表估算。history/compare/rank/screen返回research_summary；统计也可用statistics，严格环比或同比用changes。HTML使用相同确定性程序生成研究发现。

较长历史结果先写入JSON，再读取research_summary和必要原始定位，避免反复回显全部观察。

- 跨期分别说明period_samples各期有效样本和period_comparisons中的固定共同有效样本。同一批基金的变化只能用fixed_sample_codes／pairs；不能把两期不同有效池或不同TopN的均值差叫同批基金变化。需要同批研究时先固定代码池，再查两期。共同有效n=0时不得判断升降或转正转负。
- 只有两期status均为available才解释sign_transition；不可用、FALSE、缺失、成立前0都不能据以推断转正或转负。
- 用未舍入原值判断零和正负。is_true_zero与rounded_display_zero区分原始零及格式舍入为0.00%的数；不得凭显示值说“无贡献”。
- 不以10%、15%等自行划异常／极端阈值。绝对贡献超过100%仍保留；可引用mentor的通用说明，但不能推定某基金具体原因。历史贡献离散程度不等于风险贡献或基金净值波动率。
- 排名以competition_rank为实际名次，position只是展示顺序；同时展示并列情况。单基金HTML优先股债核心统计、有效变化及适当的股债联合趋势，不展示“不适用”KPI或无关的多基金说明。

## 输出与关键限制

排名默认有符号原值降序Top10，精确同值按完整代码升序，并返回有效池、实际结果数、排除条件及并列信息。股债父项不称基金总收益；六项不直接加总。贡献不等同资产权重或风险贡献，不评价经理能力。半年度平均非年化，贡献标准差非基金波动率。平均规模具体算法和分子会计定义没有提供，不自行补充。

本地命令用法见[查询契约](references/query_rules.md)。部署与数据分层见[数据访问契约](references/mcp_adapter_contract.md)，实际取数参数见[XYQuant取数](references/mcp-data.md)。

## 验收状态表述

用户已报告V0.2在WorkBuddy、DeepSeek-V4.1-Flash上的五个核心场景通过。不得把此记录扩张为所有功能或本次新版本全部客户端验收。Task 06综合研究报告及Excel导出尚未开展客户端测试；本地导出与程序回归通过也不能标记Task 06客户端完成。
