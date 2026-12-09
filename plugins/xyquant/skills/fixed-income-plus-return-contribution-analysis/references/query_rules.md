# 查询参数与多轮契约 V0.2

CLI：`python3 scripts/query.py --db ... --request-file request.json --output result.json`；错误返回码2及error/candidates，不生成正常零结果。首次先action=metadata取得源版本、latest_contribution_period、manager_periods及latest_manager_snapshot。

## 单轮字段

- action：metadata、identify、history、compare、rank、screen、managers、manager_funds、statistics、changes。
- term：identify使用的非空基金文本；funds：完整／六位代码或无歧义名称数组。代码不转数字；空funds在rank等允许正常零候选。
- period：实际ISO期末，单期默认最新收益期；history等可all。periods或period_range二选一与period互斥；只使用真实报告期，不猜日期。
- metrics：明确六项ID／中文别名，默认六项。sort_metric独立控制排序，默认本轮metrics第一项，进入多轮后记录实际生效值。
- category：原分类或数组；manager为精确姓名。经理查询未指定日期默认最新经理快照，指定日期按该期；manager_scope可period/latest/history。贡献查询按对应期经理匹配，跨期研究最新名单需先取代码池。
- filters：AND数组，每项metric、op（> >= < <= == !=）、value或other_metric恰好一项；可absolute=true比较绝对值。5%传0.05，布尔、文本、None及非有限阈值均报错。
- order：desc默认／asc／abs_desc／abs_asc；top_n默认10，上限配置；change为half_year或year_on_year；全样本历史需显式scope=universe。

参数在读取候选观察前校验，即使funds=[]或经理条件无匹配，也必须拒绝错误操作符、阈值、排序规则和指标。排名只按排序指标可用性纳入；多条件只要求涉及指标可用。并列用精确排序值，完整代码升序截断TopN，position与competition_rank/tie_count同时返回。有效候选数、实际数、基础池和排除条件分开。

statistics逐基金逐指标给valid_n、mean、sample_std(ddof=1且n>=2)、正贡献期数／占比、连续正期及极值；缺期和不可用打断连续性。changes严格查上个半年度或去年同半年度，不以最近有效期替代；delta_percentage_points=100*(current-prior)，不是相对增长率。

## 显式上下文与指标意图

输入含context、operation、patch；context有data_version、parameters、selected_funds和last_result。版本变化拒绝旧context。未承诺跨会话持久记忆，调用方负责保存并传回。

| 意图 | operation与patch |
|---|---|
| 补展示、不换排序 | query_selected；metrics为新展示列表；metric_intent=display_only |
| 已有名单改按债券排 | query_selected；sort_metric=债券贡献；或metric_intent=change_sort且metrics仅债券一项 |
| 修改筛选但仍按股票排 | query_selected或rescreen；filters为新条件；metric_intent=filter_only；sort_metric保持股票 |
| 重新找全样本 | rescreen；不继承已选代码；条件可继承，清除需filters=[]、category=null、manager=null |

metrics变动本身不表示换排序。有继承排序且排名metrics变动、既未明确意图也未显式给sort_metric时，接口拒绝并要求澄清。change_sort多展示指标时必须明确sort_metric；display_only/filter_only不能同时显式指定不同排序指标。用户口语“换成债券”需要澄清；“按债券贡献排序”应显式更新sort_metric，不能只改metrics。

query为明确请求；select_from_last将最近结果全部代码或指定子集固定为selected_funds；query_selected在此名单中继续，不默认继承旧阈值／分类／经理，除非本轮明确重给。若上一轮为排名，未显式action时名单继续操作默认rank；其他默认history。自定义新代码池用query+funds。rescreen是范围变化，不等于换排序指标，两者分别指定。

## V0.2.1研究证据

数值查询返回research_summary，范围仅是本次返回观察（TopN不代表完整候选池）。fund_histories有确定性均值／标准差／最值与源观察、正负及原始零数量；period_samples是每期实际有效样本；period_comparisons分列每期有效n、共同有效n、固定代码、固定样本两期统计、逐基金pairs及百分点变化／符号变化。均值分母为实际有效n，标准差ddof=1且n>=2。两期无共同有效记录时变化统计不可用，不外推为没有变化。changes也只在两期有效时给sign_transition。

观察中的is_true_zero是未舍入原始数值是否为0，rounded_display_zero表示按两位百分比格式会显示为0；非数值为None，不把FALSE转换成数字。排名competition_rank是实际并列名次，position是稳定的展示顺序。
