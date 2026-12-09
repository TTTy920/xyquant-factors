# MCP 数据接入

沿用宿主当前已授权的 XYQuant MCP，权限为 `research:read`；需要连接或重新授权时使用 [xyquant-login](../../xyquant-login/SKILL.md)。

## 原始值查询

调用 `query_market_observation(dataset="financing_turnover_divergence", metric="catalog")`，读取五份文件的日期覆盖、字段、可用代码和 `version`。

`metric` 为 `signals`、`equity`、`equity_csi2000`、`equity_industry` 或 `bonds` 时直接返回原始行。`signals` 的单位是人民币元；行情单位是指数点位。`codes` 按目录的文本代码传入，保留前导零。用 `as_of` 查一天，或 `start/end` 查历史；不填日期取所选代码的最新日期。每页最多50个日期，同一天可有多个指数；续页保持筛选条件并传同一 `version` 及返回的 `next_offset`。

## 完整回测取数

1. 获取上述目录。若本地受管理输入目录的来源记录版本和全部文件哈希均与本次目录一致，可以复用；否则获取新数据。
2. 调用同一工具，传 `dataset="financing_turnover_divergence"`、`metric="download"`、目录返回的 `version` 和新UUID `request_id`。网络重试沿用相同UUID。
3. 用相同的 `dataset/metric` 和返回的 `job_id` 轮询；此时不传 `request_id/version`。直到实际返回 `status="ready"`，失败或过期时按错误处理。相同数据版本共享固定一小时的临时包，访问不延长有效期，到期自动清理。
4. 将完整 ready JSON 通过不回显的 stdin 交给下载器：

   ```text
   python <技能目录>/scripts/transfer.py save --project <已有项目绝对路径> --job <任务ID>
   ```

   不将票据写入命令行参数、聊天、日志或文件。支持单次本地回环交接的宿主可用 `receive --project ... --job ...`；沿用插件的 [交接协议](../../stock-holding-diagnosis/references/host-transfer.md)，启动命令改为本技能的 `transfer.py receive`，不带 `--kind`。等待下载器实际成功，HTTP 202 只表示接受了交接。
5. 下载器验证下载包、五份CSV的大小、SHA-256和版本，保存到项目的 `xyquant-data/inputs/divergence/current/`，返回 `path`。该固定目录随更新替换，临时ZIP及旧副本在成功后清理，不按任务累积整份历史。已下载原始数据不会因一小时票据到期而失效；下一次在线研究仍先查目录确认版本。
6. 把返回目录交给 `scripts/run.py build --inputs`。计算、查询统计、图表和Excel均在本地执行。

文件为 `signals.csv`、`equity.csv`、`equity_csi2000.csv`、`equity_industry.csv`、`bonds.csv`。服务器更新这些CSV后，目录自动返回新版本，客户端重新取数；数据字段和代码约定不变时无需修改技能。
