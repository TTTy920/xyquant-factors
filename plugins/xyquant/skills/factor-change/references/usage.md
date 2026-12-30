# 客户操作与审计口径

## 快速开始

运行环境：Python 3.10+，本技能的 `requirements.txt`；保留插件自带的 `shared/factor_lab_data`。从项目根执行以下命令，`factor-change-example` 须尚不存在：

```powershell
python -B plugins/xyquant/skills/factor-change/scripts/factor_change.py run --config plugins/xyquant/skills/factor-change/examples/request.json --out factor-change-example --allow-observational
```

样例日期段和数值均为教学用，不能当实盘数据。其他项目放置输入后，通过 `--project <项目根>` 执行，`--config`、`--out`、所有源路径均相对项目根；绝对路径也必须位于项目内。输出父目录和 `--scratch`（如指定）应已存在。程序不覆盖输出，拒绝越界路径、符号/硬链接、Windows 重解析点及备用数据流。成功即使无入选亦退出 `0`，输出 `no_selected_rows` 和完整日期轴；无有效日期、坏数据或错误请求退出 `2`，不发布半成品目录。

## 输入与来源

- `start/end/as_of` 为 `YYYY-MM-DD`，`start ≤ end ≤ as_of`；`mode=daily` 表示按观察日，`snapshot` 须指定同一天且为有效观察节点。`lookback_start` 可显式限定实际读取历史的第一天（可以早于请求开始日）；省略时选择覆盖两段差分和尾部统计的最短历史。它不是对长周期 streak 起点的证明。
- `calendar` 接受 CSV 或 Parquet 单列 `date`，必须唯一升序，`coverage_end` 是源能证明已完整覆盖的自然日，不是估计值。日频用实际交易日，月末用完整自然月最后交易日，不从因子观测倒推；月末只在历月末节点产生事件。若请求同时有日频和月末条件，只在实际月末评估全部条件（日频仍用其原交易日偏移）。提供缺失的交易日历时，不能宣称已找到实际月末。
- `factor_sources` 每项声明本地 `path,source,version,point_in_time`，建议附 `sha256`。支持 UTF-8 长表 CSV `date,stock_code,factor,value[,available_date]`、`factor` 明确标识的单因子 Parquet，以及授权导出 ZIP（内含 `<因子ID>.parquet`）；后两种复用共享层的 `date,stock_cd,alpha` 或 `date,stock_code,value`。若 CSV 有 `available_date`，不能晚于观测日。`point_in_time` 只保留来源声明；RC7 未配置独立供数方可信根及可核验的发布／修订证据，必须加 `--allow-observational`。输出始终 `point_in_time:false`。提供原始可得日期可用于核验记录不晚发，但仅靠布尔值、来源字符串或自报摘要不能升级时点资格。
- `pool` 始终是**原比较池**。`type=observed` 在每个日期、每个因子用当天有限数值的股票；它不是全 A 指数或上市状态证据。`type=daily` 接受 CSV/Parquet `date,stock_code,listed`，需每个读取交易日有数据，`1` 才入池，`0` 与空表示明确不在池与未知；缺名单日不回填。`type=index` 接受本地、无凭据、完整分页的指数历史 JSON，声明 `index_code`、`point_in_time` 及匹配的 `version`；默认器仅支持共享层覆盖的 CSI300/500/1000，使用不晚于观察日的最近**已核验**快照，缺本应存在的一期即停止，不用最新静态名单。支持 `index_dates`、`constituents` 页数组或共享层的 `constituents_q1`、`constituents_latest` 分组。公开池可显式标 `visibility=public`；否则默认 `private-local`。
- `industry` 可选，接受 CSV/Parquet `date,stock_code,industry`，另声明 `point_in_time,max_age_days`，每次取不晚于当前日期且未过期的**完整截面**，不跨期逐股补标签。空值、`0`、快照内无该股票均视为未知；行业标签切换时允许展示两期动态行业名次，固定行业对照为空。
- `filter` 可选：本地目录内的 `candidates.csv + metadata.json`，声明 `path,source,version`。验证 CSV 的 SHA256、源标识、版本、截止日、有序日期轴和唯一键；仅 `selected=1` 的**同日**股票进入评估，原池成员与基准完全不因此改变。日期轴上的零入选日是有效数据，缺少日期是错误。仅同日可用快照，且上游 `as_of` 不得晚于本次 `as_of`。上游仅观察时，须在 `filter` 明确 `allow_observational: true` 且运行时加 `--allow-observational`；这只允许描述性联动。私有过滤不会因原池是公开指数而转为公开，导出的逐股候选和审计仍限本地授权使用。

除纯 `observed` 池外，上述文件来源均需声明 `source,version`，建议 SHA256 锁版本。元数据按文件记录实算 SHA256，不复制输入路径、客户规则之外的代码池或原始宿主记录。不要把账号、票据、私有名单等写进 JSON、来源标识或可分享报告。单次因子输入限制 500 万行；较长历史可按段运行，段之间保留独立回看区间，不拼接静态候选。

## 规则、方向和单位

因子定义 `{"direction":"higher","unit":"percentage_points","trailing":5}`；方向 `higher/lower` 只影响排序和方向化变化。`rules` 是 AND 条件列表，每项 `id,factor,window,periods,metric,op,value`；`window` 为 `trading/month_end`，`periods` 为正整数，`op` 支持 `>,>=,<,<=,==,!=`。条件均成立才选中；单条未知不会被当作满足，也不等同于确定失败。空值/无穷值按缺失处理、不插值、不补零；原值缺日不向相邻日期取代。

| 指标 | 定义 |
| --- | --- |
| `delta`, `directed_delta` | `x[t]-x[t-N]`；方向化指标再乘 `+1/-1`。因子自身的两端值来自独立面板，既不要求基准日属于当前过滤名单，也不要求属于基准日的原比较池。 |
| `change_rate`, `directed_change_rate` | 原值差除以 `abs(x[t-N])`；返回比例而不是百分数，负基数有显式 `absolute_negative_baseline` 标志；零基数为缺失，跨零仍用该公式，不把比例解释为传统增长率。 |
| `acceleration` | 方向化的 `x[t]-2*x[t-N]+x[t-2N]`；是等节点间隔的二阶差而非日历时间导数，缺任一端为空。 |
| `streak` | 在指定频率节点上累计连续严格改善次数，不随 `periods` 拉大步长。重复值既不增加也不重置（避免一份财报铺多日产生多次改善）；恶化归零，缺值打断。若历史左边界或缺值前未知，`lower_bound_streak` 标记下限，只有能由下限证明的条件才判真/假。没有报告 ID 时，无法区分恰好相同的两次报告；不把它们计为改善。 |
| `breakout`, `anomaly_z` | 严格突破前 `trailing` 个同频节点的方向化高点；异常是相对同一历史窗口均值、总体标准差的带符号 z 分数。窗口不含当天，缺节点或缺值不缩短窗口，方差为零时 z 留空。 |
| `rank_delta`, `rank_pct_delta`, `fixed_rank_pct_delta`, `pool_residual` | 动态名次提升为 `上期名次-本期名次`；分位提升为`本期分位-上期分位`。均按指定方向、并列平均秩；第一名 100，最后 0，只有一只取 50。固定交集只用两日均在原池且两日有值的相同股票，在两日分别重排；`pool_residual=动态分位提升-固定分位提升`，是比较集合/百分位口径的差额，不是因果归因。共同成员也会变动，需同时看原值差。 |
| `industry_rank_delta`, `industry_rank_pct_delta`, `fixed_industry_rank_pct_delta`, `industry_pool_residual` | 分行业按同样算法，固定交集还要求股票及同组比较成员两日具有相同的已知行业。行业切换导致的动态变化不可解释为同业改善。 |

`unit: null` 默认只计算排名指标并留原始端点值；不推断百分数、小数、币种、量纲。若只做同一来源、同一版本、相同原始编码尺度的原值差，可明确设 `raw_scale: "as_reported"` 启用 `delta`，如同一份授权原始 EP 面板比较 `delta > 0`。结果只代表供应商原尺度差，不报告百分比/百分点；仍禁变化率、加速度和其他幅度型规则。若不能确认编码尺度一致，不启用该选项。`EP_TTM` 的五交易日差是 `EP(t)−EP(t−5)`，不是连续五天上涨；EP 也可能因价格下跌而上升，原值差为正或排名上升都不等同盈利改善。

## 产物与串联

`candidates.csv` 是 UTF-8，无 BOM，必需 `date,stock_code,selected`，股票带 SH/SZ/BJ 后缀，键唯一，`selected` 为 `1/0`。`reason` 区分全部满足、确定失败、无法判断。只列实际评估过的原池×过滤池股票；完整 `date_axis` 保留零入选或零可评估日。`events.csv` 为每条逐日条件，含历史端点、阈值、指标、`pass/fail/unknown` 和缺数明细（如 `no_baseline_date`、`baseline_missing`、`current_missing`）。`metrics.csv` 给当期和基准原值、绝对变化、原池/行业动态及固定重排等指标；`pools.csv` 给各因子的两端、交集和缺数计数；`daily.csv` 区分原池、候选过滤、评估及入选数。

`metadata.json` 记录 `schema=xyquant-candidates-v1`、`schema_version=1`、`source`, `version`, `date_range`, `date_axis`, `as_of`, `mode`, `original_pool`, `filter_pool`, `rules`, `missing_statistics`、可用时点政策及各产物 `files.<文件名>.sha256`（元数据自身摘要打印在 stdout）。`filter_pool.metadata_sha256/source/version` 绑定实际读取的前序元数据。条件收益的 `candidate_input.filter_metadata` 指向该次 `similarity/metadata.json` 的项目相对路径，不是候选目录；消费者必须核对这三项。`candidate_audit` 仅是脱敏规则、分母和筛选计数，不携带股票代码、目标、输入路径或私有规则 ID；有伴随证据时按日对照原候选、实际规则事件、`daily.csv` 和分母。`rule_execution.json` 另绑定基期交易日轴及输入；独立核对 `events.csv` 的回看日、比较符、阈值和命中，以及 `metrics.csv` 两端值。去掉摘要也照样检查；不一致拒绝，旧输入缺足够证据标未知。旧上游包如无该摘要，规则和有效分母标为未知，不从入选结果反推。观察级输出可以显式串联作描述性研究，不可把事后源包装为历史可交易信号。条件收益需重新核验原指数、成分版本、交易信号日期及后续价格可得性，所算收益不是因子变化技能自身的输出。
