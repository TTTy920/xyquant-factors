---
name: stock-research
description: 客户版个股深度研究与持仓诊断一体化入口。支持三种按需模式：profile（个股深度画像或 factor-screening 选股原榜/边界追溯，双口径全市场+申万一级同行排名与独立标日融资余额）、diagnosis（固定四因子 30% 分档判断、四个 XYQuant 预置策略两期持仓变化与公司公告/财经新闻核验，轻量对话直出）、full（全景深度研究 + 独立分区持仓诊断）。严守不合成统一买卖评分、不虚构因果、四因子判断物理隔离且不影响画像结论、默认不上传私有名单。
---

# 个股深度研究与持仓诊断（stock-research）

使用本目录的 [安装与客户说明](references/usage.md)、[数据契约与合规边界](references/data-contract.md)、[持仓可用性规则](references/holdings.md)、[新闻检索与输入格式](references/news.md)、[OpenCode 单次回环交接](references/host-transfer.md) 与 [示例配置](examples/direct-request.json)。项目内运行 `scripts/research.py`（兼容旧轻量脚本 `scripts/diagnosis.py`）。多股排序选股用 [factor-screening](../factor-screening/SKILL.md)，因子预测能力检验用 [factor-rankic](../factor-rankic/SKILL.md)，多因子合成得分用 [factor-synthesis](../factor-synthesis/SKILL.md)。

## 自然语言意图路由与三种执行模式

按客户意图自动路由至以下三种模式之一，并遵循按需取数原则（严禁在常规研究中强制拉取百 MB 归因包或强行联网）：

| 模式 | 典型自然语言意图 | 启用模块与取数范围 | 交付形式 |
|---|---|---|---|
| **`profile`**（默认） | 「做一只股票的深度研究 / 个股画像」「追溯选股榜里某只候选或边界股」「查全市场和申万同行排名、现金流背离、融资余额」 | 10 因子同日全截面 + 申万一级行业快照（同行不足 20 只不打分）+ 独立标日 `stock_financing` + 可选 `factor-screening` 冻结追溯。**不输出四因子持有判断，不拉取归因持仓包，不强制联网查新闻。** | 原子落盘 6 份离线交付物 + 中文摘要 |
| **`diagnosis`** | 「持仓诊断」「能不能继续持有」「四因子诊断」「300/500/1000/2000 增强策略持仓变化」「近期公司公告和新闻影响」 | 固定 4 因子同日全截面（`four-factor-30pct-v1`）+ 4 个预置策略两期持仓（按需复用或下载归因包，缺失按状态机降级）+ 宿主联网核实公告/新闻。**跳过行业快照与融资余额。** | 轻量对话直出（stdout JSON 含 `report_markdown`，默认不落盘） |
| **`full`** | 「既要做深度研究/选股追溯，又要看四因子持仓诊断、策略持仓和最新公告新闻」「全景研究加持有诊断」 | 一次同日无代码筛选因子导出同时覆盖 10 因子画像与 4 因子诊断 + 申万同行 + 独立标日融资 + 按需策略两期持仓 + 宿主联网公告/新闻。 | 原子落盘全套交付物（含独立「持仓诊断参考」分区与工作表） |

## 授权与安全交接

使用当前宿主授权的 **XYQuant MCP**（首次连接或过期时使用宿主原生 MCP OAuth 授权入口：Codex 用 `codex mcp login xyquant`，Claude Code 用 `/mcp`，WorkBuddy 用原生连接器管理，OpenCode 用 `/mcps`）。禁用 SSH、网页会话或其他账号缓存代替授权。

- **隐私硬边界**：默认禁止上传私有名单。因子导出与行业快照均须省略 `codes` 或传 `codes=[]`。
- **无凭据交接**：通过可信非回显 stdin 送入 `scripts/research.py save --project <项目> --job <任务ID>`（归因持仓包加 `--kind holdings`，亦兼容 `scripts/mcp_transfer.py`）；OpenCode 同机使用 [单次回环交接](references/host-transfer.md)（`research.py receive` 或 `mcp_transfer.py receive`）。凭据绝不进入聊天、日志、文件或命令行参数。

## `profile` 与 `full`：深度研究与选股追溯规则

1. **双入口**：
   - **直接画像（`direct`）**：支持 A 股代码或名称；按名称必须经目录/快照唯一精确消歧，多匹配或部分匹配时列候选停止，绝不猜测。
   - **上游选股追溯（`screening_trace`）**：通过 `--screen-metadata` 与 `--screen-sha256` 独立重算规范化 SHA-256，校验标的位于 `candidates` 或 `boundary`，原样冻结原榜日期、分母、竞争名次、总分、分项贡献与跨界同分/剩余名额。
2. **目录核对与默认十因子**：研究前须调用 `query_factor_catalog(factor=...)` 逐一核对精确 ID、单位、方向、覆盖与授权。涵盖 `ROE_TTM`、`CFROE_TTM`、`OCF2OperProfit_TTM`、`EP_TTM`、`EP_TTM_Deducted`、`InventoryTurnover`、`Revenue_TTM_YoY`、`Amount_20D_Avg`、`CloseTrend_240D_Reg`、`FloatCap`。
   - 目录未明确单位或缩放保留「目录未明确（不猜测）」，严禁猜测换算或对未同口径确认的因子做原值相减/相除。
   - 遇到公式域或量纲异常原值必须原样保留并提示核源，严禁擅自缩放或编造原因。
3. **日期、同行门槛与融资**：
   - 明确固定日绝不回退；`latest` 须提供上海今日起倒序连续 `availability`（最多 7 天）；滞后 > 7 天触发高优先级告警。
   - 申万一级同行（默认 `mcp-sw1`）有效股票不足 20 只时按硬规则不打分并披露。
   - 个股融资余额（`query_market_observation(dataset="stock_financing", metric="balance_yuan")`）采用 `Decimal` 精确元口径、防未来数据泄露、独立标日与独立滞后告警，缺失不填零。

## `diagnosis` 与 `full`：四因子诊断、策略持仓与公告新闻

1. **四因子机械分档（`four-factor-30pct-v1`）**：固定 `ROE_TTM`、`EP_TTM` 降序，`CloseTrend_240D_Reg`、`Amount_20D_Avg` 升序；全市场平均并列秩 `top_position_pct`，前 30% / 中档 / 后 30%；7 个自然日新鲜度与至少 3 项可分档门槛；四态判断（`supports_holding` / `does_not_support_holding` / `review` / `insufficient_data`）。
2. **预置策略两期持仓（历史参考）**：覆盖 `300增强`、`xgb500增强`、`xgb1000增强`、`xgb2000增强`，优先复用当前授权版本下已校验且未过期的本地归因缓存。需要下载时用 `query_stock_data(dataset="catalog")` 核对版本，再按[预置持仓下载流程](../portfolio-attribution/SKILL.md)请求 `attribution_bundle`。策略名称和股票代码只用于本地筛选，不传给持仓接口。严格区分 `compared`、`no_comparable_previous`、`reported_only`、`catalog_only`、`no_verified_snapshot` 与 `not_available`（详见 [持仓可用性规则](references/holdings.md)）。
3. **联网核实公司公告与财经新闻**：以截止日 `D` 核查 `D−6..D`（最多 3 条，重大风险优先）与 `D−29..D−7`（最多 1 条持续重大事项），打开原文核验、`event_key` 去重并单独报告 `news.status`（详见 [新闻检索与输入格式](references/news.md)）。
4. **物理隔离合规边界**：
   - `profile` 模式绝不输出四因子持有标签或买卖建议。
   - `full` 模式中，四因子判断、策略持仓与公告新闻严格隔离在独立分区/独立工作表中，固定附带 `four-factor-30pct-v1` 边界声明（`holdings_used=false`、`backtest_verified=false`），**严禁改写或污染上方深度研究画像、`factors.csv` 与 `risks.csv`**。

## 可执行 CLI 入口

- `profile`：`python <Skill>/scripts/research.py run --mode profile --project <项目> --request ... --context ... --snapshots ... --jobs ... --financing ...`
- `diagnosis`（轻量直出）：`python <Skill>/scripts/research.py diagnosis --stock 600519.SH --project <项目> [--factor-job ... --factor-sha256 ... --factor-date ...] [--attribution-version ... --manifest-sha256 ...] [--context-stdin]`（或 `research.py run --mode diagnosis ...`，兼容 `scripts/diagnosis.py`）
- `full`（全景+诊断）：`python <Skill>/scripts/research.py run --mode full --project <项目> --request ... --context ... --snapshots ... --jobs ... --financing ... [--attribution-version ... --manifest-sha256 ...] [--diagnosis-context ... | --context-stdin]`
