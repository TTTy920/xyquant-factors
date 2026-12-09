# 指标及状态字典

| 标准标识 | 原始表 | 原始指标 | 层级 |
|---|---|---|---|
| equity_investment_contribution | 股票投资收益拆分 | 股票投资贡献 | 股票父项 |
| dividend_contribution | 股票投资收益拆分 | 股息贡献 | 股票子项 |
| equity_capital_gain_contribution | 股票投资收益拆分 | 资本利得贡献 | 股票子项 |
| bond_investment_contribution | 债券投资收益拆分 | 债券投资贡献 | 债券父项 |
| coupon_contribution | 债券投资收益拆分 | 票息贡献 | 债券子项 |
| bond_capital_gain_contribution | 债券投资收益拆分 | 资本利得贡献 | 债券子项 |

两个资本利得原名相同，用资产端与标准ID区分。股票贡献／股息／股票资本利得／债券贡献／票息／债券资本利得为别名。单独“资本利得”抛歧义错误，Agent询问或同时请求两个明确ID。

观测键是版本＋完整代码＋报告期＋标准指标。字段包含raw_field、raw_type（Excel n/s/b/e等）、raw_value、raw_xml、raw_state、status、value、number_format、sheet、cell、version。原始比例不改；0.01显示1.00%。差值100*(本期-对应期)为百分点。父项分别等于两个子项之和的关系已经核验；不把六项一起加总。

| raw_state | 研究status |
|---|---|
| 任意原始状态且报告期早于成立日 | pre_inception |
| numeric / numeric_zero，成立后 | available |
| boolean_false，成立后 | unavailable_false |
| dash_missing，成立后 | missing_dash |
| blank／boolean_true／excel_error／text_zero／nonfinite／other_text | unavailable_对应状态 |
| 源缺少记录 | record_missing，无原位置、无数值 |

成立日前后以原始日期作判断；等于成立日纳入成立后。原始数值（包括成立前0）仍存于value，但所有研究计算必须检查status=available。布尔先于数字判断。raw_xml为Excel底层v词法，s类型为共享字符串索引，不是文本解析值；raw_value保留解析后的原值，输出不把FALSE转换为0。

基金基础字段：证券代码→code、证券简称→name、投资类型(二级分类)→category、基金成立日→inception。经理字段为股票表未分组的实际日期列，日期集合须与收益指标匹配，快照原值与解析姓名分开保存。
