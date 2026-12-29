# 数据契约 v1

顶层字段 `schema_version` 为字符串 `"1"`。输入来自数据包的 `extract_fund.py`，接入方也可以用只读 SQL 实现相同 JSON。日期使用 ISO 8601，月份用 `YYYY-MM`，百分比底层使用小数，数值缺失为 JSON null。表无记录时使用空数组。

| 顶层字段 | 内容 |
| --- | --- |
| fund | fund_code、fund_name、inception_date、end_date、company、first_nav_date、last_nav_date |
| requested_alias、aliases | 命中的别名份额代码和别名份额列表 |
| window | start、end、holding_end、performance_snapshot、holding_snapshot、classification_max |
| annual | 年度收益、分类与排名，含 start_date、end_date、nav_start_date、nav_end_date、is_partial、fund_return、benchmark_return、classification_date、peer_rank、peer_count、peer_median、outrank_rate 等 |
| factor_scores | 可选。仅含同类筛选通过的 date、factor、lookback、score。HTML 和 factor_scores.csv 仅展示最新评分日 lookback 为 3 个月的记录，HTML 显示四位小数，CSV 保留底稿精度。该期无达标项时省略小节及评分 CSV |
| rotation | 按 report_date 的集中度、映射率、switch_rate、stock_score、buy_score、sell_score，含窗口起止及股价实际端点 |
| industry_allocation | 按 report_date、industry 的 stock_value_share、nav_weight、top10_weight、change_weight |
| full_industry_allocation | 可选。半年报与年报完整持仓行业明细，含 report_date、industry、stock_value_share。若明确传入空数组，报告显示该区间无完整持仓；字段缺省时使用季度前十大口径并标注 |
| benchmark、industry_standard | 885001.WI、申万一级（2021版） |
| daily_nav、monthly | 查询区间净值与基准点位、可用完整月收益和情景标签 |
| scenario_summary | dimension、scenario、months、mean_excess、win_rate、small_sample |
| concept_coverage、latest_holding | 所用概念指数总数及有成分数量；个股持仓含 `concepts: [{concept_code,concept_name,snapshot_date}]` |
| commentary | report_date、report_type、managers、market_analysis、market_outlook、analysis_source、outlook_source |
| manager_scope、section_summaries | 可选。经理任期报告标题下显示 manager_scope。各节摘要为字符串，键为 annual、allocation、rotation、scenario、concepts、commentary |

当前持仓快照仅覆盖 2026-09-30。用户选择的窗口未包含快照日，或基金缺少该期重仓报告时，`latest_holding` 为空。年度按指定窗口与自然年交集展示。切换度比较相邻已披露季度，季末前后评分窗口的结束日超过请求结束日时，提取器将评分清空。

脚本生成的 CSV 保留小数和字段名以便复用。HTML 采用中文列名和百分比显示。

