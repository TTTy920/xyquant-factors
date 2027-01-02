# XYQuant MCP 接口与宿主调用

服务名 `xyquant`，Streamable HTTP 地址 `https://47.103.215.251/mcp`，授权范围 `research:read`。宿主管理登录和工具调用。此包不注册 MCP 服务，不读取任何 API Key。服务地址仅供部署核对。使用客户端实际加载的名称，避免硬编码客户端前缀。

## 宿主适配

[xyquant.cjs](../scripts/xyquant.cjs) 定义一个纯 JavaScript 异步函数。由具备工具调用能力的宿主执行，函数的两个参数为已授权工具回调和北京时间报告日。回调接收工具短名与参数对象，返回 MCP CallToolResult 或解包后的对象。仅允许调用以下两个只读工具。

| 短名 | Codex 中常见名称 | 用途 |
|---|---|---|
| `query_market_observation` | `mcp__xyquant__query_market_observation` | 市场观察目录、最新值、分批历史 |
| `query_strategy_research` | `mcp__xyquant__query_strategy_research` | 策略目录、轮动信号和配置权重 |

若宿主提供 JavaScript 工具编排，在同一执行上下文载入随包的 `readDashboard` 函数，传入当前工具回调。以下示例适用于提供 tools 命名空间的客户端。将 report 替换为实际日期。使用宿主写文件能力，将 `JSON.stringify(data)` 写入本次新的 `RUN/market.json`，不要输出数据正文或将内容拼进命令行。

```js
const allowed = {
  query_market_observation: args => tools.mcp__xyquant__query_market_observation(args),
  query_strategy_research: args => tools.mcp__xyquant__query_strategy_research(args)
};
const data = await readDashboard((name, args) => allowed[name](args), report);
```

在具有已连接 MCP 客户端的 Node.js 宿主中，可直接使用随包的 saveMarket。传入已授权客户端实例 client、独立工作目录 runDir 与北京时间当日字符串 report（YYYY-MM-DD），不单独启动登录。skillDir 是 SKILL.md 所在目录。只有在宿主具备写文件权限时才运行。普通 Node 或 Python 进程不会自动继承其他应用的 OAuth 会话。

```js
const path = require("node:path");
const { saveMarket } = require(path.resolve(skillDir, "scripts", "xyquant.cjs"));
const missing = await saveMarket(client, runDir, report);
```

### Codex 中的文件交接示例

适用于同时提供 tools.exec_command、tools.apply_patch、XYQuant 工具及 JavaScript 编排的 Windows 宿主。在同一编排上下文中运行，skillDir 替换成当前安装的已核验 Skill 绝对路径。只载入这一份受信的静态脚本，禁止执行工具返回的行情、新闻或用户输入。若宿主不允许动态载入，改用上面的 Node 入口或由宿主预载适配器。

```js
const skillDir = "SKILL";
const src = await tools.exec_command({
  workdir: skillDir,
  cmd: "Get-Content -LiteralPath 'scripts/xyquant.cjs' -Encoding UTF8 -Raw",
  max_output_tokens: 12000
});
if (src.exit_code !== 0 || !src.output.includes("async function readDashboard("))
  throw Error("无法读取随包脚本");
const run = Function(src.output + "\nreturn readDashboard;")();
const report = new Date(Date.now() + 8*3600000).toISOString().slice(0,10);
const runDir = ".work/xyquant-" + Date.now();
const allowed = {
  query_market_observation: args => tools.mcp__xyquant__query_market_observation(args),
  query_strategy_research: args => tools.mcp__xyquant__query_strategy_research(args)
};
const data = await run((name, args) => allowed[name](args), report);
const result = await tools.apply_patch("*** Begin Patch\n*** Add File: " +
  runDir + "/market.json\n+" + JSON.stringify(data) + "\n*** End Patch");
text([runDir, report, data.missing, result]);
```

确认写入成功后把 runDir 作为 RUN。若宿主限制文件大小，请用前述 Node 文件写入接口或标准输入，不截断 JSON。执行采集前，先检查 Python 解释器的版本和可用性。Windows 的 python 命令若只是商店别名，可用已安装的 Miniconda 或其他 Python 3.10+ 解释器绝对路径。跨北京时间午夜后请重新采集。

无 JavaScript 工具编排时，宿主可按下表调用工具，按适配器的结构整理结果。无数据传递能力时应报告接入限制，不能声称完成取数。可以用 `--mcp-input -` 从非回显标准输入接收等价 JSON。

- 根对象为 `{schema:1,report,files,strategies,style,missing}`。files 是以表中快照名为键的对象。strategies 是按成长价值、大小盘顺序排列的目录记录，每条含 id、title、has_holdings、has_signals。style 保存两条策略的原始表格片段。missing 记录失败的快照名。授权头、登录信息、工具原始返回信封均不入包。
- 先调用 `query_market_observation({"dataset":"catalog"})`，按数据集核实可用性。各数据集取最新值后分别锁定 version。limit 为 50，按 next_offset 翻页，跨页校验列、版本、完整行数、日期和重复记录。常规历史取 125 个自然日，长图不足 61 个收盘时扩至 240 日。调整表和周表省略日期。面板 total 统计交易日数。
- 每个文件对象保留 columns、rows、version、unit 或 units、latest_date、period_start、period_end、previous_date 等适用字段。面板只留 date、code、close 三列。按日期升序，所有泡沫批次均附完整 available_assets。

| 模块 | dataset | metric | 筛选及返回 | 快照 |
|---|---|---|---|---|
| 股债性价比 | equity_bond_valuation | 默认 | `items=["股债性价比2.0"]`，分位单位 % | x_v |
| 万得全 A | equity_bond_valuation | underlying | `items=["万得全A","中债10年期国债收益率","美债10年期国债收益率"]`，指数点位和同日利率核验 | x_u |
| 宽基泡沫 | asset_bubbles | 默认 | 读 `available_assets`，每 9 只一批传 `items`，价格、正向和负向置信度 | x_b0、x_b1 等 |
| 基金仓位 | fund_positions | positions | 规模加权申万一级行业权重，单位 % | x_f |
| 主被动分解 | fund_positions | adjustments | 当期固定区间，含 `period_start` 与 `period_end` | x_a |
| 风格指数 | financing_turnover_divergence | equity | `000300−000852`、`399371−399370`，用收盘重算收益差 | x_eq |
| 申万一级行情 | financing_turnover_divergence | equity_industry | 31 个代码按 `render.py` 的 `IND` 匹配 | x_ind |
| 行业超大单 | large_orders | net | 一级行业净流入，亿元 | x_net |
| 市场超大单 | large_orders | market_history | 全市场超大单资金净流入，亿元 | x_l |
| 融资 | financing | market_history | 取“股票融资余额”，单位亿元，剔除基金 | x_fin |
| 换手率 | crowding | turnover_weekly | `scope="industry"`，5 日均值历史分位及变动 | x_c |
| 分位校验 | crowding | turnover_ma_rank | `scope="industry"`，对照历史截面 | x_hc |

## 两个风格模型

1. 通过 `query_strategy_research` 查询 `dataset="strategies"`，search 依次用“成长价值”和“大小盘”。按完整名称核对唯一记录和 has_signals、has_holdings，使用目录返回的 ID。首次查询后，后续请求沿用同一 version。
2. 对每条策略调用同一工具，传 `dataset="strategies"`、`strategy_id`、`version` 和 `sections=["signals","holdings"]`。默认返回倒序的最近两期合成及分项信号和最新一期配置权重。核对版本、名称、ID 和日期。版本变化整组重取一次。取数失败标明缺口，禁止从净值推算或改用网站取数。
3. `market.json` 中的 style 按成长价值、大小盘排序，每项依次为 signals.columns、按日期升序排列的两行信号、holdings.rows[0]、holdings.columns。信号 +1 分别对应成长、小盘，−1 对应价值、大盘。月末持仓按原始列名解释。

[collect.py](../scripts/collect.py) 将 style 写入 `style.json`。`--no-web` 保留 MCP 市场数据和两条轮动策略，跳过公开行情和新闻。仅交付可用模块。

## 公开行情与本地计算

[public_data.py](../scripts/public_data.py) 使用腾讯证券、新浪财经、中证指数、东方财富、上海黄金交易所和 Yahoo Finance。独立行情快照为 JSON 日期到收盘值映射。港股行情与 LPPLS 各用自身有效截止日。跨市场相关性对每对资产取起止日期都一致的最近 60 个收益区间，最近 21 个滚动窗口需 80 个配对区间。20 日波动分位与此前 252 个滚动值比较。收益率变动乘 100 得基点，分位和权重变化用百分点。计算见 [metrics.py](../scripts/metrics.py) 及 [render.py](../scripts/render.py)。

## 新闻与校验

`华尔街见闻.json`、`财联社.json`、`界面新闻.json` 仅供筛选候选。核对发布时间、事件日、数值和原文页面，去重后写入 `verified.json`。以下为字段格式，替换占位符，按北京时间输入。headline 可省略，届时自动生成跨市场副标题。链接仅在用户点击时联网。

```json
{
  "report":"YYYY-MM-DD",
  "headline":"当天主要市场收盘表现",
  "stories":[
    {"time":"YYYY-MM-DD HH:MM","title":"事件标题","text":"已核实的事实和数据","links":[["来源名称","https://example.org/article"]]}
  ]
}
```

生成前逐项检查交易日、旧快照与市场休市。行业超大单逐日合计应与市场表一致，基金期末权重应与仓位历史一致，主动加被动应等于总变化。缺少有效价格或置信度的指数不得以零补齐。来源确认失败或模块缺口应反馈实际影响，保留其余数据。
风格指数若晚于公开行情，先比对沪深 300、中证 1000、国证成长、国证价值四条序列最近 21 个重叠交易日，按两位小数报价误差核验。日期完全一致才用腾讯证券补足缺失日，保留 MCP 原始数据。利率只按同日核对，分位与不同日变化分开表述。接口错误或缺字段单列，避免推断补发原因。
