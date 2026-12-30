# Barra 风格暴露与因子收益率

独立查询不需要组合、基准、行业文件或预置持仓包。使用当前项目的 `xyquant-data/inputs/datasets/`。先校验清单、有效期和日期范围，缺包时按[取数说明](../../factor-download/SKILL.md)通过 `query_stock_data` 获取所需数据。若现有文件与新清单内容不同，请使用独立项目，保留原文件。

在本 Skill 目录下执行命令，项目参数使用已存在的绝对路径。用 `--preview` 只返回预览，`--limit` 为 1 至 50，默认 50。去掉这两个参数会把完整结果写入项目的 `xyquant-data/results/portfolio-attribution/barra-<编号>/`。仅在命令返回 `ready` 后使用结果与实际输出路径。

## 个股风格暴露

只需 `barra_exposures`。可重复传入 `--code` 和 `--factor`。省略时分别表示全部股票和全部风格。导出按年度保存 Parquet 文件和一份元数据。

```sh
python3 scripts/barra_data.py exposures --project "/项目绝对路径" --start 2026-11-02 --end 2026-11-06 --code 600519.SH --factor Size --preview
```

## 因子收益率

需要 `trading_calendar`、`attribution_market` 和 `barra_exposures`。日期按期末筛选，日历需覆盖前后周期，行情与暴露需覆盖首期的期初。可选 `daily`、`weekly`、`monthly`。周、月按完整周期的股票收益做截面回归。

```sh
python3 scripts/barra_data.py returns --project "/项目绝对路径" --start 2026-11-02 --end 2026-11-06 --frequency daily --factor Size --preview
```

沿用组合归因的全市场加权回归。始终使用期初十个风格暴露和流通市值，拒绝按个股过滤回归样本。`--factor` 只控制输出列，可重复指定 Size、Beta、Momentum、ResidualVolatility、NonlinearSize、BookToPrice、Liquidity、EarningsYield、Growth、Leverage。输出注明“本地回归估算”，保留诊断信息。遇到样本不足，说明缺失的周期，禁止补零。

完整导出包含 `factor_returns.csv`、`factor_returns.parquet`、`diagnostics.csv` 和 `metadata.json`。
