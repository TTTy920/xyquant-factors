# 配置与数据合同

## 入口

在仓库根，从 `requirements.txt` 所列依赖的本地 Python 环境运行（客户安装保留插件已有 `shared/factor_lab_data` 目录）。不访问网络，不发现凭据、不调用 MCP、不自动获取数据。所有配置中路径相对 `--project` 给出的项目根；新输出目录的父目录必须存在。不能覆盖结果，不接受符号链接、重解析点或硬链接输入。目录应用与操作系统权限由用户管控。若安装包中的示例路径不同，修改配置路径，不修改样例因子文件的字节。示例明确为**合成测试数据**，不是证券事实。

```sh
python -B plugins/xyquant/skills/stock-similarity/scripts/similarity.py --config plugins/xyquant/skills/stock-similarity/examples/daily.json --output similarity-example --allow-observational
```

随包 `examples/daily.json`、`examples/panel.csv`、`examples/calendar.csv` 是完整合成输入。独立交易日轴有三个交易日：3 月 3 日有入选，3 月 4 日候选所需指标尚未公开、没有入选，3 月 5 日无因子数据、也没有入选。不要把示例数值解释为真实证券记录。

## 运行配置

- `mode`：`snapshot` 要求 `start == end`；`daily` 要求 `calendar`，CSV `date` 或 Parquet `date: timestamp`，覆盖完整请求区间、按日无重复。`start <= end <= as_of`；逐日信号只使用各日收盘时可用的数据，即使总 `as_of` 晚于该日也不纳入晚发数据。日内可用性及财报修订链需要客户单独验证。数据大时按月份分区运行（最多 370 个交易日、200 万条使用中的因子记录，底层另有内存上限）。
- `target`：`{"code":"001309.SZ"}`；或 `{"name":"德明利"}`、`{"code":"001309","name":"德明利"}`。名称或无后缀代码需要 `names` CSV `date,stock_code,available_date,name`，只用首观察日准确一致的名称，不模糊匹配、不猜交易所；后续始终使用解析出的代码。目标可以不属于候选池，但其观察日在授权因子数据中必须存在。目标始终不入选，默认不参与尺度拟合。
- `sources`：每项指定 `path`、内容 `sha256`、无敏感信息的 `version`、`basis`。一次任务必须同版本同口径。
  - `basis: "declared_available_date"`：UTF8 长表 CSV `date,stock_code,factor,value,available_date`。`date` 为观察日，`available_date` 为本记录真实首次可用日；只使用 `available_date <= date` 的精确同日记录。不要把晚公布或重述后的值装进旧日横截面。缺值空着，±Inf/NaN 作缺失；重复日期/代码/因子键拒绝。按输入声明屏蔽迟发值并核对文件 SHA256；行内日期和自行计算的哈希不足以独立认证发布时间和修订链。RC7 一律要求 `--allow-observational`，输出 `point_in_time:false`，矛盾的前序时点声明拒绝。
  - `basis: "observational"`：既有 MCP 因子 ZIP（因子名 `.parquet`），或单因子 `.parquet` 并加 `factor` 字段。共享加载器识别 `date,stock_cd,alpha` 等标准列；按观察日取值，不填补。必须用 `--allow-observational`，元数据标 `point_in_time:false`，观察数据不用于正式历史信号。来源缺版本可使用明确标为 `artifact-<sha前缀>` 的内容版本，不冒充供应商版本。
- `pool.authorization`：`"panel"` 表示**调用方确认整批因子导出授权作候选**，以该日请求因子出现的股票键为界；不代表全 A 股上市范围，若有未出现在导出中的授权标的，必须改用显式授权 CSV `date,stock_code,available_date` 才可保留这些候选并审计其缺失。
  - `{"kind":"authorized","authorization":"panel"}` 使用授权池。
  - `{"kind":"index","authorization":"panel","path":"mcp-index.json","index":"000905.SH","coverage_end":"2025-03-31","max_age_days":45}`：沪深300、中证500、中证1000与共享接口接受的别名。`path` 为既有原生 MCP 聚合响应，包含 `index_dates` 以及 `constituents`（或 `constituents_q1`、`constituents_latest`）相容分页。采用不晚于当日的最新完整公布标签，否则不选；已知更新未取到时拒绝改用旧快照。`coverage_end` 是调用方声明的快照应用截止，不是源数据的发布日期；缺少覆盖证据不能填更晚日期。`max_age_days` 是可用快照最大自然日龄；不向更早日期回填。不确认成员生效日或源修订，需 `--allow-observational`。
  - `{"kind":"peers","authorization":"panel","path":"industry.csv","layout":"daily_csv"}`：CSV `date,stock_code,available_date,industry`，只匹配同日与目标相同的非空行业，不补旧分类。或 `layout:"mcp_pages"`，再指定 `scheme:"sw1"` 或 `"zx1"`、`coverage_end`、`max_age_days`；`path` 为完整原始 industry 页列表，多期时依次拼接各期完整页组。使用不晚于当日的最近整期，`coverage_end` 表示允许沿用至哪一观察日，不宣称来源当日更新；不逐股回填。行业分类生效日未验证，需 `--allow-observational`。
  - `{"kind":"watchlist","authorization":"panel","path":"watchlist.csv"}`：本地 `date,stock_code,available_date`，每个交易日独立选取，不把今天自选列表套到过去。加 `--private-local`。只输出入选代码及其细节，保留未通过原因的汇总、不输出未入选者代码、不输出自选文件名或校验值；输出仍含入选成员身份，绝不可上传、公开或作跨技能共享输入。非入选日体现在日期轴。
- `prior_candidates`（可选）：`{"path":"previous-local-result","source":"factor-change","version":"<生产者版本>"}`。先验 `metadata.json` + `candidates.csv` 必须同项目、版本和摘要吻合、截止日不晚于本次，逐日只取同日 `selected=1` 再与原池相交。没有入选的日期保留为空，缺日期报错；快照只用于同日；观察日串联须显式 `--allow-observational` 并向下游传递 `point_in_time:false`。私有候选不可用作共享输入。
- `rules`：`features` 按优先顺序列 `{factor,weight}`（正权重）；`method` 下述四选一；`top_k` 为每日近邻数量上限。`condition_stage` 默认为 `before_top_k`（二次条件通过者中取近邻）；设为 `after_top_k` 则先取近邻，再做二次条件，失败者**不递补**。`reference_complete:true` 只用匹配特征全有值的股票作为统一参考分母；`reference_target:true` 允许目标若属于原池且满足同样参考条件参与拟合，但仍不参与候选排名。`percentile_convention:"average_rank_pct"` 使用参考池内平均并列秩除以参考分母；参考池外未命中任何同值时使用经验插入分位。默认 `mid_ecdf`。可选 `max_distance` 限制差异，`min_reference` 至少多少个非空参考样本（默认 3），`min_coverage` 取共同有效的保留匹配特征权重占比（默认 1），`min_match_features` 至少几维共同特征（默认 1），`correlation_threshold` 触发绝对 Pearson 冗余控制（默认关闭），`ridge` 马氏协方差对角正则（默认 `1e-6`，可设为 0）。`conditions` 为 AND；每项指定 `factor,op,rhs`，`op` 是 `gt/ge/lt/le`；`rhs:"target"` 同日比较目标原值，`rhs:"constant"` 另填 `value`；任一缺失或失败不入选。二次条件与匹配计算独立。请先核实单位和条件方向，例如 EP 原值不是 PE、比率正值也不能替代分母检查。

## 距离、边界处理和归因

参考池默认不含目标，按原池授权及上游交集定义；候选二次条件失败也不改变拟合。各日各因子独立贴合。常量、低参考覆盖维剔除并记录；开启冗余控制时，按特征顺序对共同非空样本检验绝对 Pearson，超过阈值的后项剔除并留原因。目标或候选缺值不补零，按共同维与配置覆盖门槛拒绝；降门槛会产生不同子空间，距离可比性变弱，尤其余弦可在一维失真。默认 `distance_scale:"normalized_weights"` 用有效共同维权重和归一。`distance_scale:"raw_weights"` 仅用于 `percentile` 和 `zscore`，必须显式设 `matching_mode:"complete"`，所有候选和目标都须有全部保留维度的值，防止缺失维度反而缩短距离；若也要求配置中的全部原始匹配维度有值，另设 `reference_complete:true`。`percentile_convention:"endpoint_rank_pct"` 对池内并列平均秩使用 `(r−1)/(n−1)`。并列采用距离四舍五入 12 位，竞争排名，代码升序确定严格 K 上限；超上限同距标记 `top_k_tie`。

| 方法 | 度量 | `contribution` 合计 |
|---|---|---|
| `percentile` | 同一参考池的中位次经验分位（`(#<x + #<=x)/(2n)`），加权欧氏距离 | 距离平方 |
| `zscore` | 总体标准差变换后的加权欧氏距离 | 距离平方 |
| `cosine` | 标准化向量逐维乘 √权重再单位化；零向量拒绝 | 半个单位向量平方差之和，即 `1−cos` |
| `mahalanobis` | 用共同维完整参考样本估计协方差，作用于 √权重乘标准化差；样本不足拒绝，奇异则按配置正则化或拒绝 | 有符号的 `v_j(C⁻¹v)_j` 之和为距离平方；负项表示协方差抵消 |

分数 `1 / (1 + distance)`，不是概率；不同方法、日期或池的分数不应直接当作收益或持仓信号比较。`audit.csv` 留主过滤理由、条件总状态及 `shortlisted` 标记，`dates.csv` 给出逐日原池、参考分母 `fit_count`、近邻数和入选数，`features.csv` 提供每条二次条件和差异归因；空值不代表零贡献。`diagnostics.json` 有逐日缺失、拟合状态、实际源快照、降维和协方差状态。HTML、Excel 都是离线限量预览，完整审计以 CSV/JSON 为准。

## 候选接口

UTF8 `candidates.csv`：`date(YYYY-MM-DD),stock_code(带交易所后缀),selected(1/0),score,rank,reason`，`(date,stock_code)` 唯一。`metadata.json` 含 `schema/source/version/mode/start/end/as_of/date_axis/original_pool/rules/point_in_time/missing/files`，`files[name].sha256` 是对应文件字节摘要。`dates.csv` 是每个观察日和入选计数：即使某日无持仓或无任何候选行，也不能从日期轴删除。`candidate_audit` 只提供脱敏规则、有效分母和每日计数。RC8 传递时独立核对 `rule_execution.json`、`audit.csv` 中的执行上限、排名和选中状态，以及 `features.csv` 中的实际比较值、方向和阈值。删除或重算摘要不替代逐行证据；旧输入未能核实的规则标未知。二次条件的计数分母是距离门槛内的候选（`after_top_k` 只计入已取的近邻）；通过、失败、缺失分别报告。若 CFROE 条件在已评估候选中全过，报告会明确提示它没有额外筛选效果；无样本不算全过。相似仅由所选特征及参考池定义，不代表同业或同主题。现有正式交易链路应拒绝 `point_in_time:false`，明确允许的链路只能作描述性观察；任何客户结果仍按授权范围保管。
