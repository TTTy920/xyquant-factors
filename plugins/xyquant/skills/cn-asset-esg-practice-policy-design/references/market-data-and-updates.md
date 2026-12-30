# 机构数据与更新

按[研究包下载说明](mcp-data.md)准备当前版本后，在项目目录用 market_store.py 查询或导入月度快照。不同版本分目录存储，旧库及其本地导入保留。

## 数据口径

机构按非货币公募管理规模排序，计算为同源同期间总规模减货币型规模。只使用同一张来源表，不把最新总规模与另一日期货币规模相减。规模缺失无名次。来源年表未标季度时只保留年，不能改写成最新季末。未来可导入统一时点CSV替代，字段为manager_name、total_aum、money_aum、nonmoney_aum，单位亿元；直接给nonmoney_aum也可。

投票默认全部附件记录，不筛年份。明确赞成、反对、弃权的行计有效议案意见数，作为总数与排名；意见缺失、母议案或子议案提示单列，不当作赞成。投票产品数加总表示已知产品参与议案次数，不是股数表决权；缺失不能当1。保留源行及完全重复标记，默认不去重，核查时可切换。各排名并列最小名次。

国内产品沿用提供方“基金名称”“基金合同”触发来源两类分类。不能把合同中包含ESG因素自动等同协会“主要应用可持续策略”。默认只统计存续期，基金数按管理人及全称合并，并列编码数；规模为已披露编码行样本加总，不声称覆盖全部份额。银行理财排除；终止产品保留查询但不计存续数。

独董提名使用第一页统计表的“基金公司”“公司家数”“上市公司清单”。按涉及上市公司数统计，而非提名事件、候选人、当选人数。联合参与的多家机构分别保留参与关系；行业独立公司数需对清单去重，不能将机构数相加。原表未标年份时，数据期间需标明是接收日期或待确认，不能自行补年份。

公开政策只将现有已收录公开来源标记为已收录，其他为未核查/未收录；不得将客户内部草案算为公开政策。未来需要公开检索时由AI查看官方网站原文，记录标题、链接、核验日期和检索范围，再纳入证据库；当前工具不宣称已自动爬取全部机构官网。

## 更新与验证

使用CLI导入原Excel并给数据快照日期。保留旧版，每个文件以内容哈希幂等导入。旧日期不会成为最新日期；同日期修订作为新版本保留。比较产品快照时，“新增”指样本新增编码，“当期未出现”不等于清盘，策略变化为原文变化、不自动解释为方法类别变化。

CLI示例：
```text
python scripts/market_store.py import-products /path/products.xlsx --asof 2026-12-27
python scripts/market_store.py import-nominations /path/nominations.xlsx --asof 2026-12-30
python scripts/market_store.py import-votes /path/votes.xlsx --asof 2026-05-21
python scripts/market_store.py overview --sort nonmoney_aum
python scripts/market_store.py manager 易方达基金管理有限公司
python scripts/market_store.py products --category 基金合同
python scripts/market_store.py snapshots
```

管理人历史名称只按assets/manager-aliases.json中有公开更名依据的映射归并，不按模糊相似度合并。原始来源名称在payload保留。新别名录入后已有库运行MarketStore.migrate_aliases，发生键冲突须核实原数据，不静默覆盖。

海外产品可通过import-overseas导入JSON数组。每条至少code、manager、name、country、source_url、strategy，可附regulatory_label、currency、active、benchmark、asof等。海外数据单独快照，不计国内机构表；不自动换算币种、不把SFDR等标签转换为中基协类别。未导入时明确无数据。本版未实现自动抓取，未来采集器输出相同规范化输入后走现有导入层。
