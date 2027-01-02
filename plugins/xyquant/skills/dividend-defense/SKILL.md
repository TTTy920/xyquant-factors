---
name: dividend-defense
description: 红利抗跌skill。用 XYQuant 提供的 A 股月末因子缓存离线查询股票分项得分、可视化排名，按原维护版抗跌 F_10 或用户自选的股息率、波动、盈利周期、股息稳定性等指标和筛选规则构建月度或季度红利增强目标组合。
---

# 红利抗跌skill

月末因子由 XYQuant 按授权提供，下载到用户项目后离线计算。仅限获授权的研究环境。用户说“最新”时先查目录并报告实际缓存日期。指定月份按文件名匹配当月交易日，不用其他月份替代。指定代码时在全市场计算完成后再查询。

## 操作

### 月末数据接入

使用 Python 3.10+ 标准库。在用户项目目录执行，以下脚本、规则和模板路径均相对本技能安装目录，执行时换为绝对路径。用户传入完整 CSV 或 CSV.gz 时直接用原来的位置参数，跳过 MCP 和缓存。

1. 调用 `query_strategy_research(dataset="dividend_defense", metric="catalog")`，从 dates 确定实际月末。这是独立数据集，不使用策略展示工作簿和持仓查询。
2. 执行 `python scripts/mcp_inputs.py check --version <version>`。把本次计算的 `--rules`、`--date`、`--start`、`--end` 或 `--all` 参数同步给取数脚本。默认只取最新适用月末。若返回 ready，复用已校验的本地文件。
3. 若返回 download_required，调用 `query_strategy_research(dataset="dividend_defense", metric="files", version="<version>")`。把结构化结果通过标准输入交给 `python scripts/mcp_inputs.py save --version <version>`，保留第 2 步相同的日期和规则参数。需要本机中转时，把 save 换成 receive，按首行返回值将完整的 files JSON 以 `Content-Type: application/json` 和 `X-XYQuant-Local: <local_nonce>` POST 到 `http://127.0.0.1:<port>/mcp-job`，以接收脚本的最终结果为准。下载凭据不写入命令行、文件或报告。仅在版本更新时重新查目录，缺期或未授权时如实说明。
4. 取得 ready 后，把返回的 directory 作为下列命令的 `--cache` 参数。用户明确要求离线时可指定已核验的缓存目录，报告实际覆盖范围。参考文档中的 `assets/cache` 对应这里返回的目录。原始月末文件缓存在项目的 `xyquant-data/inputs/dividend-defense/`，股票、规则及计算结果均留在本地。

将 --out 替换为用户工作区的独立结果目录，同路径会覆盖同名输出。只查询时也可复用相同口径的现有输出。

~~~powershell
python scripts/run.py --cache "<directory>" --out 结果/抗跌
python scripts/run.py --cache "<directory>" --rules assets/红利增强.json --start 2025-12-31 --end 2026-11-30 --out 结果/红利增强
python scripts/run.py --cache "<directory>" --date 2026-11-30 --out 结果/单月
~~~

- 默认使用最新一个适用月末和抗跌原维护版。全历史用 --all，指定区间包含两端。用户只要求个股画像时，查个股评分.csv，输出代码、日期、分项分数、主要贡献和入选状态，附评分看板.html。看板可搜索简称或代码，切换月份，点击任一股票看分项。股票不在当月在市有价样本时如实说明。
- 自定义时读 [规则与数据](references/规则与数据.md)。把自然语言转换为工作区 JSON，区分硬性过滤、评分方向与系数、持股数、加权和频率。用户也可双击 assets/规则编辑器.html 选择并下载 JSON。用 --rules 指定文件，不改内置模板。不支持的规则明确说明，不自行替换。若只指定“股息率前30%并考虑波动、盈利周期、股息稳定性”，使用红利增强模板，主动说明三项等系数、30只等权和股息率波动代理。
- 新数据用首个位置参数传完整月末 CSV，字段见参考。外部文件单独计算，不自动拼接缓存。按月检查可选、初筛、有效和入选数量，缺列或不足时报告。组合答复附目标组合.csv、评分看板.html 和使用规则.json，标明是目标权重。不得据此声称成交、收益、实时更新或已消除前视。
