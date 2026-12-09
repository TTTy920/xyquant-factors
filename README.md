# xyquant

在 Codex、WorkBuddy 或 Claude Code 中查询已授权的因子与策略资料，把选定的数据保存到当前项目，并在本地完成个股持有诊断、因子RankIC测试、多因子合成、组合风格与行业收益归因。Windows、macOS 和 Linux 共用同一份插件包。

## 安装与授权

下载开发分支的仓库 ZIP 并解压，或在本地检出 `feature/direct-mcp`。在客户端添加本地插件市场时，选择解压后含有 `.agents/` 和 `plugins/` 的目录，再安装 **xyquant**。支持指定 Git 分支的客户端也可以直接添加该分支。[下载开发分支 ZIP](https://github.com/TTTy920/xyquant-factors/archive/refs/heads/feature/direct-mcp.zip)

在 Codex 桌面端打开「插件」添加市场后安装。在 WorkBuddy 打开「插件市场」，添加市场来源并安装。Claude Code 可在 `/plugin` 中添加本地仓库目录并安装 `xyquant@xyquant`。解压的插件包本身包含清单、连接配置和全部 Skill。

第一次查询时，按客户端的连接提示打开 XYQuant 网站，使用自己的账号登录并授权，回到客户端继续提问。因子、日期和研究资料的可见范围由该账号的授权决定。运行本地下载脚本需要 Python 3.9 或以上。

插件已内置 [xyquant-login](plugins/xyquant/skills/xyquant-login/SKILL.md)。在使用数据的客户端说“帮我连接 XYQuant”即可；已有授权时可以直接查询。WorkBuddy 桌面用户若遇到 `invalid_target`，可说“用本地连接器授权 XYQuant”。这条可选路径需要 Python 3.9+ 和带 npm/npx 的 Node.js 20.18.1+，首次使用按提示把生成的 `xyquant-local` 配置添加到 WorkBuddy。

四个业务 Skill 需要 Python 3.10 或以上，各自依赖位于 `plugins/xyquant/skills/<名称>/requirements.txt`。

## 网站入口

[研究网站](https://47.103.215.251/factors/preview/) · [个人空间](https://47.103.215.251/factors/preview/#personal-space) · [因子下载与最近导出](https://47.103.215.251/factors/preview/#factor-download) · [注册账号](https://47.103.215.251/factors/preview/register.html) · [接入说明](https://47.103.215.251/factors/preview/#plugin)

OAuth 连接通过客户端原生入口授权和管理；个人空间用于账号资料、API Key 与因子下载。

## 使用示例

- “有哪些成交量相关因子？我可以查哪些日期？”
- “把 ROE_TTM 在 2026 年 9 月、所有已授权股票的数据下载到当前项目。”
- “科技策略按什么原理选股？这只股票在指定月份的策略因子值是多少？”
- “用 XYQuant 诊断一下 600519.SH，看看四因子排名和策略持仓变化。”
- “用我的月末持仓做组合收益归因，基准选沪深300。”
- “用我的因子文件做2025年3月的周频RankIC测试，股票池为全A。”
- “把 ROE_TTM 和 EP_TTM 等权合成，查看指定日期的综合分数。”
- “用市场复盘做一期最新跨资产复盘，生成中文网页报告。”
- “用单资产 LPPLS 泡沫复盘分析这份日收盘价，生成历史信号和中文网页报告。”

因子数据通过远程 MCP 查询和导出。通用因子下载沿用当前 MCP 授权：`get_export(include_download=true)` 返回仅适用于该文件、五分钟内有效的下载凭据，本地脚本保存并校验文件，无需再次网页登录。下载成功后，客户端会给出经过校验的文件路径。也可以登录[个人空间的因子下载](https://47.103.215.251/factors/preview/#factor-download)，在「最近导出」下载同一份文件；网页会话独立管理。

组合收益归因使用 `portfolio-attribution`：支持客户自带持仓，或选择300增强、xgb500增强、xgb1000增强、xgb2000增强四个预置策略。策略和基准权重、快照通过 `query_stock_data(dataset="attribution_bundle")` 取得，本地缓存按服务端声明的有效期校验。市场收益、市值、Barra暴露、行业和日历从项目基础数据目录读取。Barra 使用期初十个风格完整、流通市值为正的股票构建回归样本；Brinson 分析行业配置和选择贡献。计算和报告交付在本地完成。

RankIC测试使用 `factor-rankic`：因子可以来自用户文件或 MCP 授权导出；复权价格、交易日历和历史在市状态来自项目基础数据目录。按日、周、月、季频计算，在本地交付 `report.md`、`rankic.xlsx` 和 `metadata.json`。

个股持有诊断使用 `stock-holding-diagnosis`：通过现有 MCP 获取 ROE_TTM、EP_TTM、CloseTrend_240D_Reg、Amount_20D_Avg 四个因子的同日授权截面，以及四个预置策略的持仓和快照。在本地计算单只 A 股的因子排名与两期持仓变化，交付判断依据、因子排名、策略持仓三部分。

多因子合成使用 `factor-synthesis`：用户指定2–10个因子，按因子方向计算同日共同样本的分位分数，支持等权、手动权重、历史RankIC均值或RankICIR权重。在本地交付 `scores.csv`、`report.md` 和 `metadata.json`。历史权重需要可比且覆盖足够历史期数的RankIC结果。

期货研究提供四个本地计算 Skill：`futures-member-diagnosis`（拥挤度、会员热力图及会员比较）、`futures-strategy-comparison`（股指/商品/国债策略表现、信号及收益贡献）、`equity-basis-analysis`（股指基差与历史分位）、`equity-relative-value`（跨期及跨品种配对）。四个 Skill 通过 `query_futures_data` 按需直接查询已发布研究数据，在用户电脑运行原计算代码。共享代码与[取数说明](plugins/xyquant/shared/futures/references/mcp-data.md)位于 `plugins/xyquant/shared/futures/`，需要 Python 3.10+ 及该目录的 `requirements.txt`。

指数行业配置使用 [etf-index-allocation-research](plugins/xyquant/skills/etf-index-allocation-research/SKILL.md)：通过 `query_index_allocation_data` 按需直接查询指数成分权重、历史申万分类和 ETF 映射，在本地计算行业分布、集中度、跨期/跨指数差异、成分贡献并生成图表。

A 类网下打新测算使用 [ipo-return-calculator](plugins/xyquant/skills/ipo-return-calculator/SKILL.md)：通过 `query_ipo_data` 获取 IPO 发行工作簿，在本地按账户规模、年份和板块测算打新收益，支持月度、年度与个股明细。用户也可直接提供本地 Excel。

跨资产市场复盘使用 [cross-asset-market-review](plugins/xyquant/skills/cross-asset-market-review/SKILL.md)：直接获取公开行情与新闻，在本地生成单文件 HTML，覆盖宽基、行业、股债金、美股观察股、相关性和波动分位。HTML 入口需要 Python 3.10+；PDF 入口沿用原包的 ReportLab 与 Windows 微软雅黑字体配置。

单资产 LPPLS 泡沫复盘使用 [single-asset-lppls](plugins/xyquant/skills/single-asset-lppls/SKILL.md)：读取用户提供的 CSV 或 Excel 日收盘价，至少需要 250 个有效交易日，在本地计算正负向泡沫置信度、信号区间和事后收益，交付离线 HTML、两张 PNG 与两份 CSV。原包包含多进程计算、本地拟合缓存和 256 行合成示例数据，不调用 MCP 取数。环境检查要求 64 位 Python 3.10.20 及 `scripts/requirements.txt` 中的固定依赖版本；万得全A宽基周报口径另需用户提供对应底稿。详见技能内的[首次使用说明](plugins/xyquant/skills/single-asset-lppls/首次使用.md)。

行业资金观察使用 [a-share-industry-capital-flow-monitor](plugins/xyquant/skills/a-share-industry-capital-flow-monitor/SKILL.md)：通过 `query_market_observation(dataset="capital_flow_monitor")` 读取无损原始 JSON，在本地运行行业资金面板、融资复盘、行业历史和股票样本五类功能。交互 HTML、Excel 及计算沿用随附代码。Python 3.10+、Node.js 22.12+，首次在技能 `original/` 下执行 `npm ci --ignore-scripts --no-audit --no-fund`。基础输入在 `xyquant-data/inputs/industry-capital-flow/` 复用，按文件校验及更新；服务器不为该入口创建临时压缩包或计算任务。

行业轮动研究使用 [industry-rotation-backtest](plugins/xyquant/skills/industry-rotation-backtest/SKILL.md)：通过 `query_strategy_research(dataset="industry_rotation", metric="catalog"/"files")` 读取授权的原始工作簿，在本地查询行业观点、排名与持仓并执行策略或用户因子回测。支持申万与中信一二级行情，团队内置因子属于申万一级；其他体系使用用户提供的同体系因子。计算、图表及 HTML、真实 Excel 和对话交付沿用随附原版。Python 3.10+，依赖见技能 `requirements.txt`；工作簿在 `xyquant-data/inputs/industry-rotation/` 校验复用，服务器不为该入口创建临时包或计算任务。

基于利润表的固收+基金收益拆分使用 [fixed-income-plus-return-contribution-analysis](plugins/xyquant/skills/fixed-income-plus-return-contribution-analysis/SKILL.md)：通过 `query_fund_return_data(dataset="catalog"/"workbook")` 获取授权的原始 Excel，在本地使用原版 SQLite、查询和导出脚本分析六项既有收益贡献，支持基金识别、筛选排序、比较、经理快照、描述统计及 HTML、Excel、CSV、图表交付。原始工作簿在 `xyquant-data/inputs/fund-return/` 校验复用，源版本变化时按原版流程建立候选库；服务器只提供原始数据。

基金持仓与行业超低配分析使用 [fund-holdings-allocation-research](plugins/xyquant/skills/fund-holdings-allocation-research/SKILL.md)：`query_fund_holdings_data` 按基金和报告期返回原始资料、完整持仓及季度重仓股，行业分类与指数成分复用 `query_index_allocation_data`。本地按原版处理份额映射、披露时点、股票资产口径、行业超低配及跨期变化，交付文字、表格、PNG 和结果 JSON。仅查询所需数据行，临时格式转换完成后清理，不下载基金全库。

## 基础数据与本地目录

指标背离有效性观察与回测使用 [indicator-divergence-backtest](plugins/xyquant/skills/indicator-divergence-backtest/SKILL.md)：读取用户两份CSV／Excel或同表两列指标，支持日、周、月及混合频率、可用时间与披露滞后，按指定均线和区间回测股债、大小盘、价值成长与31个行业，交付交互HTML、Excel底稿和结果JSON。行情通过 `query_market_observation(dataset="financing_turnover_divergence")` 获取，计算和报告生成在本地完成；融资余额与沪深成交额保留为内置演示。需要 Python 3.11+，依赖见技能内 `requirements.txt`。按日期查询直接返回原始值；完整回测通过同一工具的 `metric="download"` 获取五份CSV，服务器共享缓存固定一小时。本地输入保存在 `xyquant-data/inputs/divergence/current/`，格式转换只在同目录准备内置指标和版本信息，更新覆盖，临时下载文件完成后清理。

四个业务 Skill 将缓存、用户输入和结果放在项目的 `xyquant-data/` 内。基础数据严格读取 `xyquant-data/inputs/datasets/<数据集>/` 下的文件及对应 `manifest.json`：`adjusted-prices`、`trading-calendar`、`listed-history`、`attribution-market`、`barra-exposures`、`industry-classification`。具体计算按需要读取其中的数据集。

RankIC 基础数据通过 `query_rankic_data` 下载；归因基础数据通过 `query_stock_data` 分成市场、暴露、日历、行业四包，持仓包独立提供。公共下载器校验后直接放入项目基础数据目录，详细流程见[基础数据下载](plugins/xyquant/references/datasets.md)。服务器按需生成每包、共享固定一小时，到期清理；客户端下载临时文件在完成后清理。因子查询、导出和既有持仓取数继续使用现有 MCP。数据文件、用户输入和授权凭据不进入插件包。

期货查询行缓存在 `xyquant-data/inputs/futures/queries/`，四个 Skill 共用；必要表转换为 `xyquant-data/inputs/futures/queried/` 中的一份输入，结果在 `xyquant-data/results/futures/`。指数行业配置仅查询所需指数和月份，缓存位于 `xyquant-data/inputs/index-allocation/queries/`。这些查询不生成服务器下载包。

通用因子下载保存在 `downloads/factors/`；四个业务 Skill 使用自己的 `xyquant-data/mcp-cache/` 缓存。客户端应按对应 Skill 的接收命令保存下载任务。

当前插件加载 `xyquant-login`、`factor-download`、`portfolio-attribution`、`factor-rankic`、`stock-holding-diagnosis`、`factor-synthesis`、`futures-member-diagnosis`、`futures-strategy-comparison`、`equity-basis-analysis`、`equity-relative-value`、`ipo-return-calculator`、`cross-asset-market-review`、`single-asset-lppls`、`etf-index-allocation-research`、`fund-quarterly-viewpoint-analysis`、`active-equity-fund-visuals` 、`indicator-divergence-backtest`、`a-share-industry-capital-flow-monitor` 、`industry-rotation-backtest` 、`fixed-income-plus-return-contribution-analysis` 和 `fund-holdings-allocation-research`。

通用因子保留目录、预览和导出四个工具，`get_export` 增加可选的文件下载凭据；策略与团队介绍统一使用 `query_strategy_research`，市场信号继续使用 `query_market_signals`。科技策略知识及策略个股因子值接口开发阶段暂不开放。

## 维护

启用的 Skill 放在 `plugins/xyquant/skills/<名称>/` 中。公共数据模块位于插件根目录，业务下载辅助代码位于 `plugins/xyquant/shared/`。归档 Skill 位于仓库根目录的 `disabled-skills/`，不进入插件包；旧期货会员持仓入口归档于 `disabled-skills/futures-member-position-analysis-20261208/`；本次替换前的三个完整 Skill 位于 `disabled-skills/czx-pre-replacement-20261125/`。

```sh
python3 -m pip install -r plugins/xyquant/skills/factor-rankic/requirements.txt -r plugins/xyquant/skills/factor-synthesis/requirements.txt -r plugins/xyquant/skills/portfolio-attribution/requirements.txt -r plugins/xyquant/skills/stock-holding-diagnosis/requirements.txt
python3 -B -m unittest discover -s tests
python3 -B -m unittest discover -s plugins/xyquant/skills/portfolio-attribution/tests
python3 scripts/package.py
```

安装包和 SHA-256 校验文件输出到 `dist/`。

期货与指数行业配置的 Skill 和直接 MCP 调用统一按条件查询数据行，使用版本固定的分页返回，不打包。Skill 接收完整所需数据后，在本地执行计算、归因对账和图表输出。

基金季报观点研究使用 [fund-quarterly-viewpoint-analysis](plugins/xyquant/skills/fund-quarterly-viewpoint-analysis/SKILL.md)：`query_fund_quarterly_reports` 按基金、季度、基金类型或对应季度经理直接返回完整原文，不生成下载包。Skill 按原版执行观点提取、跨期与多产品比较，并在本地交付离线 HTML、Markdown 或 Excel/CSV；本地 SQLite 只接收所需数据，季度数量自动识别。

主动权益基金画像使用 [active-equity-fund-visuals](plugins/xyquant/skills/active-equity-fund-visuals/SKILL.md)：`query_active_equity_data` 按基金、日期和数据类别直接返回净值、历史分类、年度/月度记录、行业配置、重仓、概念及观点原文。原版提取与出图脚本在本地完成自定义区间排名、情景统计及 HTML、PNG、CSV 交付，不下载全库。
