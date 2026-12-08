# 查询计划与连续追问

同一对象在当前性质/期限/范围内有同方向明确及条件性依据时，qualifications同时保留两类；默认明确筛选命中明确依据，条件性筛选也可命中条件性依据。matched_qualifications和matched_opinion_ids标记本次匹配依据，opinions、explicit_opinions、conditional_opinions保留各自证据与触发条件。单基金统计仍只计一次，有明确依据时主分类为明确，附带条件性观点不消失；不是把两组基金重复累加。conditional派生字段在“所有方向依据均为条件性”时为true，has_conditional表示是否存在条件性依据。方向相反的混合判断规则不变。

由Agent把客户自然语言转换为JSON，代码不负责普遍语义理解。CLI --question只提供常见演示语法，不能替代Agent。所有计划使用UTF-8文件并传--plan。

```json
{"kind":"screen","period":"2026Q3","fund_type":"主动权益","sample_only":true,"where":{"op":"AND","conditions":[{"object":"科技","direction":"乐观","qualification":"明确"},{"object":"股票","direction":"乐观","nature":"投资价值判断"}]},"limit":50}
```

kind支持single、screen、logic、history、compare、consensus、distribution。funds是基金名称或代码数组；名称非唯一时失败并返回候选；基金代码唯一、保留份额。period支持YYYYQn或季末日期。history可设置periods数组，否则使用数据集全部报告期。compare需同一object及同一nature或nature数组；不指定nature时程序拒绝混合比较。

where叶子可指定object或object_id、direction、nature、horizon、detail、qualification和include_subthemes。qualification默认明确，亦可条件性或全部；全部保留混合分化项，不折中。AND/OR可递归嵌套。开放主题查询必须同时明确合适的标准对象与detail，不能用关键词命中自动补观点。相对价值在意见记录中独立展示，不改写为绝对价格预测。

连续追问传同一--session。within_previous=true用上轮完整匹配代码（不受展示limit影响）限定范围。默认继承period、fund_type、sample_only和明确scope_codes。简单AND追问新增对象条件；同对象改方向/期限等时替换该对象条件；复杂OR提交完整where并设置replace_where=true。清除范围需reset_scope=true；清除条件可提交完整where并replace_where=true。session数据存SQLite，不把Agent自然语言记忆作为唯一依据。

每次结果包含effective_plan、coverage、matched_codes、rows及必要的source/evidence字段。未指定模型版本时查询最新的当前规则已校验结果，并展示实际版本；指定actual_model_id时只用该版本。没有完成范围时返回待分析，不返回未提及。缓存不匹配规则、文本或模型时不视为当前已分析。

分布/共识必须sample_only=true，并列出样本分母及覆盖。样本只有部分期的记录，不能把样本基金在其他期的普通记录混入样本统计。共识/分歧的最后解释由Agent依据真实已校验观点写，代码负责分类计数和证据矩阵。


## 参数与继承

默认性质及view_basis见research-methodology.md。示例：

```json
{"kind":"screen","nature":["市场走势判断","投资价值判断"],"where":{"object":"股票","direction":"乐观","view_basis":"relative","relative_to":"债券"}}
```

全局nature、horizon、detail、view_basis、relative_to、include_subthemes可作为叶子默认值，叶子明确取值优先。多对象查询使用全局detail时应同时指定object约束该主题，或直接在对应叶子指定detail，避免对所有对象套同一个主题。session继承manager_original以及上述显式字段。修改相同对象时仅更新新给定字段；改变主题需显式提供新detail；置null可清除detail、nature、horizon、relative_to或manager_original。复杂OR或同对象多个细分条件更新仍需完整where并replace_where=true。

single可选objects数组定义本次请求范围；默认23个标准对象。即使本次单对象请求完成，fund_report_analysis_state仍显示23对象完整报告状态。样本外single返回不在样本范围，rows为空、coverage分母0，不提供该期原文；history只返回样本record_id对应的报告期，并列出排除记录ID。

全面比较调用compare_funds.py，输入funds、period和comparisons数组，每项含object及可选nature、detail、horizon、view_basis。未指定comparisons时逐个比较23对象的默认性质，每个对象/性质单独单元格。结果含matrix、comparison_summary、cell_coverage和原文证据，Agent再写主要共识与分歧。此编排保留原单对象compare，未增加新的数据源。

## V0.3专题计划

kind=topic（或mode=topic）支持funds或manager、object、detail、related_objects、period/periods/period_start/period_end/last_n、nature、horizon、fund_type、sample_only、actual_model_id、within_previous和reset_scope。last_n选择数据集最近N季，可用period作为截至期；periods为精确数组，不能混用其他时间模式。显式更新任一时间字段替换旧时间组，其他显式条件继承；修改object清除旧detail及related_objects。最近2季不跳过缺失或未关联季度。默认不限制nature/horizon，显式限制仅改变判断、不删相关材料；不支持limit静默截断。专题scope仅代表专题完整，不能写入综合23对象完成率。切换综合mode=comprehensive并给对应kind。
