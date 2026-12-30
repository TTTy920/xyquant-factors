# 条件收益：本地运行与数据契约

RC8 未接入可信原始发布／修订证据来源；任何研究运行均须显式配置 `allow_observation_only:true`，不能以 `market_close`、`available_date`、候选布尔值或重新计算的哈希升级点时资格。行级可得日期只用于限制读入观测。上游有伴随证据时必须独立校验实际排名、比较值、回看日和事件，去掉可选摘要不会跳过这些检查；无法验证的旧规则不写成已验证。该核验用于发现包内不一致，不认证可同时重写所有原始与伴随证据的文件来源。

## 输入

Python 3.10+；运行环境需 `numpy`、`pandas`、`pyarrow`、`openpyxl`，不联网。所有路径相对于 `--project`，输出必须是不存在的项目内目录。运行 `-B` 禁止写入 Python 字节码；Excel 中间文件限制在输出目录内，并在结束时删除。样例 `examples/float-cap-observation.json` 使用此仓现成的 2025 日频归因市场 `float_cap` 和项目既有的本地共享面板，不把这份数据宣称为发版附件。安装版请替换数据路径、版本和校验值。不能用季度样本 `data/rankic/float-cap-2025-quarterly` 冒充日频面板。

| 输入 | 字段及约束 |
| --- | --- |
| `calendar` | `date` 唯一，必须是独立、完整的市场交易日轴。禁止用候选出现的日期推导日历。支持在信号窗后继续提供日历，分析只读到 `as_of`。 |
| `listed` | `date,stock_code,member`（现有上市表是 `listed`，用 `column` 映射）。1=已上市、0=明确非上市；缺失不是 0。`listed` 或 `daily_membership` 池必需。 |
| `pools` | 每个池须 `id`、`visibility: "public"`。`kind: "listed"` 用历史上市态；`"daily_membership"` 须提供同键、同值域的 `membership` 文件，跟上市态取交集；可加 `index_code` 核验上游指数/版本。无成员行=未知，不做静态回填。`"upstream_evaluated"` 仅在明确 `security_scope` 且有逐日候选包时可用，不传 `listed`，仅把当日上游实际评估的行作为原池；原池之外的成员状态没有结论。多个池分别重算分位与对照，不合并持仓或复用其他池排名。 |
| `factors` | `date,stock_code,value`；每个因子可配置单文件或版本、可用性一致的不重键分片数组；`market_close` 是**用户对当日收盘已可用**的声明；`available_date` 需要可用日字段，当日未可用不入选，也不事后回填；`observation`（默认）只有观测日，必须设 `allow_observation_only: true`。输入不能保证尚未覆盖的历史修订。 |
| `prices` | 日频正值 `date,stock_code,adj_close`，应是同口径复权收盘价。实际可用截止不晚于 `as_of`、可选 `price_through` 和文件最后有效价日期中的最早者。内部缺行/空值与截止截尾分开。不可把停牌日上一报价填成可成交价。 |
| `industry`（可选） | `date,stock_code,industry`；筛选信号前最近一次**整张**行业快照，默认距信号不得超过 70 自然日（`industry_max_age`），同行业池缺失单独计数；不从未来或更早个股行补值。快照有实际公布滞后时，请上游按公开可用日期提供。 |

表文件支持 UTF-8 CSV 与 Apache Parquet（`.parquet` / `.pqt`），无网络路径。源对象需要 `path,version`，建议固定 `sha256`；支持 `column`、`code_column` 映射。在只读 MCP ZIP 可对每个因子显式指定 `member: "FloatCap.parquet", column: "alpha", code_column: "stock_cd"`，不解包到磁盘，不读取作业中的下载 URL 或凭据。股票代码须六位且带 `.SH`、`.SZ` 或 `.BJ`；日期为 `YYYY-MM-DD`（Parquet 同日零点），唯一键在读入窗口内核验。CSV 缺值留空。文件 SHA256 和版本是可追溯证据，不是来源真实性或点时性质的证明。

单日模式 `mode: "snapshot"` 要求 `start == end` 与单一观察交易日；如没有当日上市表，可用 `kind: "observed_snapshot"` 明确表示因子有观测值的公开授权截面，不等同于全市场市场池。无需也不允许复权价和样本外选项。当前数据仅输出名单和覆盖，不比较未来收益。

## 规则和历史范围

`natural_rule`、`rules`、`candidate_input` 三选一。自然语言不是任意指令，支持同级 `且` 或 `或`，不能混用；不支持任意表达式、机器学习信号或模糊指示。`parse` 的 JSON 是可确认的等价转换。例：

| 受限短句 | 规则口径 |
| --- | --- |
| `ROE_TTM 不低于 0.1` | 原值阈值；该值仅在用户知道因子单位时有意义。 |
| `FloatCap 位于最高 30%` | 同日原池内按升序平均秩除以有效股票数，使用 `>0.7`；并列不会被任意截开，实际占比可偏离 30%。 |
| `FloatCap 分位较 5 交易日前上升至少 2 个百分点` | 本日和准确的五个交易日前**各自原池**的分位之差，不用缺值前后其他日期替代。 |
| `X 较 5 交易日前上升至少 0.02` / `X 较 5 交易日前下降至少 2%` | `delta` 为原值差；`pct_change` 仅当上一原值为正，取比值减一。未知单位时优先用秩变化，勿臆造因子单位或收益。 |
| `X 过去 20 交易日 Z值 大于 2` | 今日相对前 20 个交易日（不含今日）的总体标准差 Z 值；窗内缺值/恒定不可判定。 |

结构示例：`{"all":[{"factor":"FloatCap","kind":"rank_delta","lookback":5,"op":"ge","value":0.02}]}`。`op` 为 `gt/ge/lt/le`；另可用 `kind: "threshold"`、`"percentile"`，不含 `lookback`。字段严格校验。任何要求的分项不可判定均不输出该股当日行（包括 OR 下未齐全的行），保留当日日期和缺失计数。不把未知转为 `selected=0`。预热数据只读过去对应的交易日。

## 三技能串联

每个输出池为一个独立候选包：UTF-8 `candidates.csv` 必含 `date,stock_code,selected`（唯一日期/代码键，0/1；消费端可忽略 `score,rank,reason`），和 `metadata.json`（`schema=xyquant-candidates-v1`、`source`、`version`、`start/end`、`as_of`、`date_axis`、`mode`、`original_pool`、`rules`、`files.candidates.csv.sha256`、`missing`）。包含**无入选、无记录**的日期。`selected=1` 是当日条件命中，未做事件降频；`events.csv` 才是降频后的事件。导出只能在授权范围内留存。

消费同技能、`factor-change` 或 `stock-similarity` 的日频包，以 `candidate_input` 替换 `rules/natural_rule` 并删去 `factors`；保留同一公开原池和独立日历，需要 `allow_observation_only: true`。对于相似 → 因子变化 → 条件收益，例如：

```json
{"candidate_input":{"path":"results/run/change","source":"factor-change","version":"1.0.0","filter_metadata":"results/run/similarity/metadata.json"},"evaluation_cutoffs":["2025-03-31","2025-04-30"],"as_of":"2025-04-30"}
```

`filter_metadata` 指本次相似候选的 `metadata.json`，不是目录；按因子变化 `filter_pool.metadata_sha256/source/version` 及日历、证券范围核验。两级已核验元数据才是实际规则的来源；`candidate_audit` 只提供脱敏计数摘要，冲突拒绝。未传前序元数据时报告为未知，不从脱敏摘要或入选名单反推规则或池。报告注明上游日期、证券范围、规则和证据指纹，不复制输入路径、原始因子值或逐股审计。

指数池同时对照 `index_code` 和历史成分版本。按目标窗口对齐日期轴并重验哈希，拒绝更晚 `as_of`、重复主键、私有池、快照及越出已知历史原池的入选行。无输入行不代表上游证实未选；已知 `selected=0` 才可用于同行业对照。串联保持同日，不能将当前名单回填给任何历史链路；源端仅有观测日时整条链路仍只属历史观察。

## 收益、样本外与报告

- 信号日收盘后观察；`entry_lag` 默认 1，最小 1。`horizons` 默认 `[1,5,20,60]`；第 `h` 期从入场收盘到随后第 `h` 个交易日收盘，收益为 `exit_price/entry_price-1`。持有区间按独立日历定位；退出在截尾之后归 `immature_entry/exit`，窗口内缺价归 `missing_entry/exit_price`。未来尚不可定位的计划日期留空，绝不向后找价或补零。无手续费/涨跌停/冲击成本的成交模拟。
- `trigger: first` 取整个信号窗口内每只股票第一次命中；`edge`（默认）取每轮连续命中的首日，直到出现确知不命中才复位。未知不复位；如果边沿被过滤，连续命中不会递延成新边沿。`every` 则审查每次命中。`cooldown:N` 丢弃距上次接纳信号不超过 N 个市场交易日的触发；`overlap:drop` 默认按最长持有期拒绝同股入场不晚于上一事件计划退出（包括未成熟），`allow` 保留但不假定样本独立；原始候选包不受这些事件设置影响。冻结同一界限、候选文件和降频策略，仅延长评价截止时，`event_set_sha256`（按日期和股票排序的去重后事件键指纹）必须一致；新行情只会改变成熟和价格覆盖，不会产生新信号。
- `evaluation_cutoffs` 默认信号期末 `end` 和最终估值日 `as_of`；显式传入时首末日期同此、按升序，同日只计一次。主报告用最后截止，固定敏感性使用同一信号键并排给每次触发、每股首次、冷却 5 交易日（距上次接纳信号≤5 个交易日抑制；三口径均允许重叠）。同时给事件/股票数、超出每股首次与距上次触发≤5日两种重复率、分开计未成熟和缺价、有效日期块数与区间限制；后成熟组贡献是组收益和除以后截止所有有效事件数，与其它组贡献加总等于后截止均值。它反映样本构成，不是信号效果；不得按结果择优。
- 无条件基线是同信号日原池中同入场、退出且价格有效股票的等权均值（含信号股，不是市场基准）。匹配对照只用同日同历史行业、确知未命中且同窗口有效的原池股票；缺行业或无组则留空。以有效事件为配对单位，聚合配对差；对照股票可重复，不是做多/做空回测。
- `oos_start` 之前的信号只有退出严格早于边界时计入训练段；跨界退出标记 `purged`，不计入训练或样本外。边界之后信号归 `oos`，仍独立报告截尾；事件去重状态延续过去已知信息。一条规则在看样本外之前固定且未用于规则选择，才可声明 `oos_rule_frozen:true`。该字段及规则指纹是声明，不是独立核验；未声明时仅为时间切片。
- `summary.csv` 给全样本、按信号年、训练／清理／样本外，按池各自生成；分别给原始、无条件、匹配基线和配对差。统计事件数、可用分母、未成熟/缺价、均值、P10/中位数/P90、严格 `>0` 比例（差值列是超额为正比例）。95% 区间做 1200 次整交易日非重叠区块自助抽样，块长至少 `max(date_block_sessions, h+entry_lag+1)`，保留同日横截面和块内时序相关性；少于 8 个有数据区块不报区间。区间不校正远距离依赖、多重试验、幸存偏差、行业选择或分布漂移。
- `events.csv` 给入/退出日及实际价、状态、对照样本数和差值；`daily.csv` 给日期轴、覆盖、入选数。`path.csv` 按入场后每步汇报收益分布，同一事件不同步的成熟/缺价可能不同，**不是净值曲线**。`report.html` 无外部脚本/资源；`report.xlsx` 体积过大时单工作表按 Excel 行数上限截断，完整 CSV 未裁，`report.json` 说明截断。`sensitivity.csv` 和存在不同截止时的 `maturity_contribution.csv` 给完整固定口径明细；对话使用 `dialogue.md` 的客户可读摘要。多池索引见 `pools.json`，每池一组文件可单独审计。不会覆盖现有目录。任何研究结果都不是可成交收益、因果解释或未来收益承诺。
