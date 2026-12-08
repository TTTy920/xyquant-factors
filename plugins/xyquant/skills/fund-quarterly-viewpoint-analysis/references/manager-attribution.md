# 季度经理关系与研究归属

正式数据源为新版Excel：A:F基础字段、G:Y季度经理名单、Z:AR季报全文，19期表头必须逐期一致。E列继续保留为manager_original，仅辅助展示或明确的原始字段检索，绝不用于季度归属。

本批名单实际分隔符为英文逗号。按逗号拆分，仅去姓名首尾空白，保留WANG AO、Jean  Paul Dupont等姓名内部空格、大小写和复合姓名，不做相似姓名合并。0及空白为缺失；独立NULL/Fetching等明确占位符亦不视为姓名。原始名单JSON及来源G:Y单元格全部保存。没有唯一人员ID，查询统计以精确姓名为单位，同名人员可能无法区分。

季度名单表覆盖每个基金—报告期，包括缺失；fund_period_managers拆成每人一条关联，保留原始名单、人数、来源文件/表/单元格和数据版本。名单变化按相邻两个季度的姓名集合比较，不把顺序变化当人员变更；任一期缺名单时只标无法判断变化，不从缺失推断全部退出或新增。不推断精确任职起止日期。

季报始终属于基金产品或管理团队公开披露材料。多经理产品在经理查询中标共同管理，不能声称某一经理独立发言。个人姓名只代表与该期该产品关联。同一经理各产品不一致时逐产品展示，不强行生成唯一个人观点。名单变更前后只观察基金观点与逻辑差异，不归因于某位经理、不评价投资能力。

## 经理QueryPlan

经Agent语义理解后使用query_viewpoints.py --plan，经理精确姓名填manager，不填manager_original。

- manager_latest：默认数据集最新期，返回该期关联产品。最新期未关联时展示最近有关联期，不自动改期。
- manager_history：可用period_start、period_end、periods、object、nature数组、horizon等限定，只返回季度名单中确实关联的基金期记录。
- manager_compare：同一经理同一报告期的不同产品分别比较，可带object和nature；未指定对象时保留宏观/资产/行业各自观点。
- manager_screen：在基金—报告期内先算完整AND/OR，再关联经理。and_scope固定same_fund_same_period，不将不同产品分别成立的叶子拼成经理观点。manager可省略以筛全部经理。
- manager_changes：必须明确funds（1—20只），可给period_start/period_end及object/nature等，展示相邻季度新增/减少名单、前后基金观点证据。

```json
{"kind":"manager_screen","manager":"张三","period":"2026Q3","where":{"op":"AND","conditions":[{"object":"股票","direction":"乐观"},{"object":"可转债","direction":"乐观"}]},"and_scope":"same_fund_same_period"}
```

连续追问沿用session，继承经理、基金范围、报告期及已明确观点条件。“在刚才结果中”设置within_previous，沿用完整结果代码，不受展示limit截断。manager字段可切换经理，reset_scope清除原范围。切回基金查询时显式manager=null；历史关系不由原E列回填。

结果counts分别列fund_products、fund_period_records、distinct_period_texts、manager_names和manager_product_rows；文本去重单位为报告期＋哈希，姓名不是唯一人物ID。coverage以去重后的基金—报告期为分母，多经理不会把有效报告或已分析数重复累加。表格导出保留季度名单、查询匹配经理、共同管理状态、归属说明和数据版本。

纯文本分析请求不携带季度经理属性，仍按报告期、文本、研究规则和实际模型身份缓存。缓存复用只复用语义结果；查询时从新记录和季度经理表回填来源及名单。旧经理归属、旧单元格、旧会话不直接迁移。真实库没有已授权分析结果时应显示待分析，不把关键词或名单变化代作观点。

## 时间替换和底稿

manager_history连续追问将period、periods、period_start、period_end视为一组时间条件。新请求显式含任一时间字段时，先清除此组历史条件，再应用新值；经理、基金和其他观点条件继续继承。没有新时间字段则沿用原时间条件。periods为非空精确报告期数组，更新后不再被旧范围裁剪；起止范围更新后不保留旧periods。只给起点时终点默认为数据集最新期，只给终点时起点默认为数据集最早期。单一period是经理历史查询的截至期，非单期列表。periods与非空起止范围同请求提交时报错，请Agent明确选择一种表达方式。

经理最新及未限定对象的历史底稿，按每只基金每期的标准对象object_states展开，保留各自方向、状态、核心逻辑、原文证据和来源，以及该基金该期的经理名单、查询匹配经理、共同管理和归属说明；未分析或未提及状态不伪造方向。已限定对象的历史报告保持对应对象范围。名单变化底稿按变更前后阶段分别展开，附变更前报告期、变更后报告期、新增经理、减少经理及名单变化状态。CSV和Excel遵守同一口径。
