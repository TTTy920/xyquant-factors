# 取数与本地缓存

使用宿主当前已授权的 XYQuant MCP，权限为 `research:read`。需要重新授权时使用 [xyquant-login](../../xyquant-login/SKILL.md)。不另存 API key 或 OAuth token。

1. 调用 `query_market_observation(dataset="capital_flow_monitor", metric="catalog")`，获得 16 个原始 JSON 的大小、SHA-256 及整体 `version`。
2. 调用同一工具，传 `dataset="capital_flow_monitor"`、`metric="files"` 及目录的 `version`，不传 `items`，获得完整输入的临时读取地址。没有队列和任务轮询，每个地址对应一份原始 JSON 的 gzip 传输，不生成 ZIP。
3. 将完整返回 JSON 通过不回显的 stdin 交给：

   ```text
   python -X utf8 "<技能目录>/scripts/inputs.py" save --project "<已有项目绝对路径>"
   ```

   不将票据写入命令行参数、聊天、日志或文件。支持单次本地回环交接的宿主可使用 `inputs.py receive --project ...`，沿用[交接协议](../../stock-holding-diagnosis/references/host-transfer.md)，不带 `--job` 和 `--kind`。HTTP 202 仅表示接受了交接，须等待进程实际返回 `status="ready"`。
4. 下载器只读取与本地校验不一致的文件；检查传输大小及哈希、解压后的原始字节大小及哈希、完整版本，然后保存到固定目录 `xyquant-data/inputs/industry-capital-flow/`。授权地址和票据不写入缓存清单。失败可以重试，已完整读取的文件复用；运行入口不会接受不完整或混合版本的数据。
5. 使用 `run.py` 运行本地计算。它与下载器共用缓存锁，研究不复制基础数据。`manifest.json` 记录源版本与文件校验值，临时文件结束后清理；结果目录保留用户的报告。数据更新时按新目录替换变化的文件，不按每次研究另存整套历史。

当前服务器同一份市场观察资料内保留原始 JSON 字节。授权读取地址有效 15 分钟，过期重新调用 `files`；本地已校验数据不会因地址到期失效。服务器数据更新后旧版本请求返回版本变化，重新读取目录和完整输入，不混用两次版本。

## 原始输入范围

| 数据 | 文件 |
| --- | --- |
| 行业融资、日历、行业目录及更新 | `industry-financing-snapshot.json`、`industry-financing-update.json` |
| 个股融资、样本和市场分母 | `stock-financing-snapshot.json` |
| 北交所一级行业成交额 | `beijing-industry-turnover.json` |
| 龙虎榜基础、增量和证券标识 | `dragon-tiger.json`、`dragon-tiger-update.json`、`dragon-tiger-level1-update.json`、`dragon-tiger-level2-update.json`、`dragon-tiger-stock-ids.json` |
| 超大单基础、增量与历史 | `super-orders.json`、`super-orders-bank-update.json`、`super-orders-electronics-level2-update.json`、`super-orders-gross-history.json`、`super-orders-level1-update.json`、`super-orders-net-history.json`、`super-orders-secondary-net-history.json` |

读取完整历史是为了原版滚动分位、前序交易日、31 个一级同行排名及二级贡献。单行业的近 20 日查询仍不能只用该行业 20 行数据替代。JSON 保留元级十进制文本、缺失值、覆盖标记、行业父子映射、历史日期、来源切换及证券标识，不重新取整。

其他 `query_market_observation` 数据集仍可直接查询某日的指标，但已有页面的金额展示精度与历史分位算法不等同于本技能原版算法，不把 `financing.balance_rank/share_rank` 等结果填入本技能输入。
