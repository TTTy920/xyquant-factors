# 执行与数据接入

使用 Python 3.10 或更新版本和 `requirements.txt` 中的依赖。以下命令的当前目录为本 Skill 根目录。源表以只读方式加载，路径来自本机已有数据配置。结果 JSON 和图表写入本次指定的可写目录。

## 数据配置

`--config` 指向项目中的 JSON 文件。文件路径可为绝对路径，也可相对于配置文件。没有已配置的基金数据时，说明需要哪些输入。

```json
{
  "fund_catalog": "inputs/fund-catalog.xlsx",
  "fund_master": "inputs/fund-master.xlsx",
  "full_holdings": "inputs/fund-full.parquet",
  "heavy_holdings": "inputs/fund-heavy.parquet",
  "industry": "inputs/industry.sqlite3",
  "index_constituents": "inputs/index-constituents.parquet",
  "index_catalog": "inputs/index-catalog.json"
}
```

| 字段 | 输入 |
|---|---|
| `fund_catalog` | `全部基金` 工作表。证券代码、证券简称、是否初始基金、投资类型(二级分类)、业绩比较基准、跟踪指数代码、跟踪指数名称。 |
| `fund_master` | 基金基本信息 `Sheet1`。基金代码、基金简称、基金主代码及初始基金代码。初始份额关系以明确的字段为依据。 |
| `full_holdings`、`heavy_holdings` | 完整股票持仓和季报重仓股 Parquet。基金代码、报告期、股票代码、序号、持股数量(股)、市值(元)、占股票总市值比例、占资产净值比例、股票总仓位、信息发布日期。比例为小数，展示时转为百分比。 |
| `industry` | `industry_sw1` SQLite 表（`snapshot_date, security_code, sw1`），或同批 `date, wind_code, sw1` 的申万月频工作簿。直接使用已有的指数分析 SQLite 可减少反复读取大型 Excel。 |
| `index_constituents` | 可选的本地指数成分 Parquet（`date, index, wind_code, sec_name, i_weight`）。指数 `i_weight` 存为百分比。也可提供同期股票简称。 |
| `index_catalog` | 可选的指数名称与资产类型目录。JSON 形式为 `{"indices": [{"code": "000300.SH", "name": "沪深300", "asset_class": "equity", "aliases": []}]}`。也可使用有 `etf_mapping` 的指数分析 SQLite。`industry` 本身是该 SQLite 时会自动查其目录。 |

股票简称可由同期指数成分数据提供，简称缺项时使用完整证券代码。目录中可维护精确指数别名及 `equity`、`other` 或 `unknown` 的资产类型。合同基准中的并列、权重不清或指数名歧义时，列出实际候选并让用户指定。

## 本地动作

```text
python scripts/analyze.py resolve --config <配置.json> --fund 015679.OF
python scripts/analyze.py holdings --config <配置.json> --fund 015679.OF --scope heavy --out-dir <结果目录>
python scripts/analyze.py profile --config <配置.json> --fund 000001.OF --scope full --out-dir <结果目录>
python scripts/analyze.py compare --config <配置.json> --fund 000001.OF --benchmark 000300.SH --out-dir <结果目录>
python scripts/analyze.py changes --config <配置.json> --fund 015679.OF --start 2025-12-31 --date 2026-06-30 --out-dir <结果目录>
```

- `holdings` 默认查最近标准季末，可改用 `--scope full`。`profile`、`compare` 和 `changes` 默认用完整持仓。用 `compare --scope heavy` 计算季度披露区间。
- `--date` 接受 `YYYY-MM` 或 `YYYY-MM-DD`。显式报告期必须存在。`changes` 的 `--start` 默认取所选口径的上一个可用报告期。`--as-of YYYY-MM-DD` 按实际披露日期选择当时已发布的报告。
- 默认比较基金实际报告期与截至该报告期的**同月**指数快照。基金和指数共用截至两者较早日期的同月申万一级标签。明确说明基金报告日和指数快照日存在的日历差异。
- 给定 `--out-dir` 时，标准输出返回 `result_path` 及实际生成的 `chart_path`。打开结果 JSON，按报告模板使用数值及对应图表。`--no-plot` 可用于文字输出。省略结果目录时直接返回 JSON。
- `gap_pp` 是已归类权重之差。季报或分类缺失时，按 `direction` 和 `gap_lower_pp` / `gap_upper_pp` 解释超低配。`direction` 为「待确认」时，展示已披露权重和可行区间。
- 对基金代码歧义、初始关系无法核验或当期数据缺失，按结果的 `status`、`code` 或 `reason` 提示。在基准选择或基准覆盖受限时，继续交付能核对的基金持仓和行业配置。图表附件使用实际生成的绝对路径，优先选择较短的文件路径。

## 复用 XYQuant 在线指数成分

当当前宿主已连接 `query_index_allocation_data`，可用其一期或两期的完整成分页覆盖本地指数输入。先用 `resolve` 获得指数代码，按实际报告月核验 `index_dates`，选择同月、报告期及以前的实际快照。随后用 `dataset="constituents"` 查询**该指数全成分**。沿服务返回的 `next_request` 取完分页，同轮使用同一 `data_version`。

将原始 `structuredContent` 或完整 MCP 响应逐页保存到一个 JSON 数组。执行 `compare` 或 `changes` 时加 `--index-pages <分页响应.json>`。脚本核验日期、版本、分页和成分完整性。两期比较需要同一个指数的两期快照。提供在线分页时，指数结果按这批实际返回的数据计算。基金端仍使用已配置的持仓和基金信息，基金与指数双方统一用配置的申万一级行业表。
