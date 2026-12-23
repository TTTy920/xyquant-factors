# 数据契约与合规边界（stock-research V1）

## 1. 因子目录核对（`context.catalog`）

- 接受 `query_factor_catalog(factor=...)` 返回的原样 JSON（支持中文 `"降序"`/`"升序"` 与 `first_date`/`last_date`/`description`/`label`）或规范化字典。
- 每个请求因子必须精确匹配目录 ID；方向缺失记为 `unspecified` 且不打分（除非请求显式提供 `direction_override`）。
- **单位与异常值不猜测、不擅自缩放**：目录未显式给出单位或数值缩放时记 `unit_confirmed=false`（展示「目录未明确（不猜测）」），不自动换算小数/百分比/金额单位，也不在跨指标比较中对未确认同单位的数值直接做差或相除（例如 `stock_financing` 的元口径余额不得与未明确金额单位的 `FloatCap` 相除）。若因子原值超出全市场 P1–P99 / 5×IQR 或比例/增速类因子在无单位说明下出现极端量级，程序标记 `is_anomaly=true` 并原样保留存储值，在中文摘要、Markdown、HTML、Excel、CSV 与 `risks.csv` 中统一提示核对数据源与财报，严禁擅自缩放、断言实际业务/营收涨跌幅或编造原因。

## 2. 日期与新鲜度规则

- **固定日不回退**：`date` 为 `YYYY-MM-DD` 时固定按该日核验导出，不得回退前一日，禁止提供 `availability`。
- **最新模式（`latest`）**：须在 `context.availability` 中提供自运行基准日（默认上海今天）倒序连续的每日核查记录，最多 8 条（滞后不超过 7 个自然日）；7 日内无共同日时停止并请用户指定固定日。
- **滞后 > 7 天告警**：无论固定日还是最新模式，当 `(as_of - research_day).days > 7`，或 `stock_financing` 独立标日相对研究日/基准日滞后超过 7 天时，自动生成高优先级风险与告警。

## 3. 双口径截面排名与同行硬门槛

- **授权全市场截面**：剔除非 A 股与非有限值，按目录方向计算竞争名次（1、1、3）、并列数与平均并列秩方向分位 `score_pct = 100 × (2×worse + tied − 1) / (2×(N−1))`（0–100，越大越靠前），以及靠前位置 `top_position_pct = 100 − score_pct`（越小越靠前）。
- **申万一级同行截面**：取不晚于研究日的最新申万一级行业快照（默认 `mcp-sw1`；仅客户显式指定时可用 `snapshot` 或 `local`，不静默混源）。
- **同行有效不足 20 只不打分**：`peer_min_stocks` 强制 `>= 20`。单因子在目标股所属申万一级行业内有效样本数 `< 20` 时，同行名次、方向分位均置空，状态记为 `insufficient_peers`，并记入 `risks.csv`。

## 4. 个股融资余额（独立标日）

- 来源：`query_market_observation(dataset="stock_financing", metric="balance_yuan", codes=[标的代码], start=..., end=...)`。
- 兼容 `columns: ["日期", "<标的代码>"]` + `rows: [["YYYY-MM-DD", "十进制元文本"], ...]` 格式。
- 使用 `Decimal` 精确解析元文本，禁止包含晚于研究日的行（防未来数据泄露）。
- 取不晚于研究日的最新有效观测日作为**独立标日**，缺失时不填零。

## 5. 上游 `factor-screening` 冻结追溯

- 仅读取 `<项目>/xyquant-data/results/factor-screening/` 下的常规非链接 `metadata.json`。
- 独立重算 `canonical_digest` 核对 `sha256` 一致性（支持 `screen-v2` 与 `screen-v1`）。
- 目标股必须位于原榜 `candidates` 或 `boundary` 中，完整冻结原榜日期、打分分母、竞争名次、总分、分项贡献、同分组代码及剩余名额。

## 6. 隐私、安全与研究伦理

- 默认不上传私有名单；因子截面与行业快照均禁止定向 `codes` 过滤。
- 复用 `factor-download` 下载校验与 `xyquant_data` 路径隔离，拒绝符号链接、目录穿越及外部写入；凭据不落盘、不入日志与元数据。
- **不虚构因果，不设统一买卖评分**：现金流背离、扣非差异与存货周转分析仅输出可验证数据观测与待核查财报项。
