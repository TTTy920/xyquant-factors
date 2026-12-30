# XYQuant 研究资料

1. 在当前宿主使用已获 `research:read` 授权的 XYQuant 连接。每个新任务先调用 `query_esg_data(dataset="catalog")`，再调用 `query_esg_data(dataset="bundle", version=<目录返回的 version>)`。如版本变化或凭据过期，重新取目录及凭据。不要发送客户资料或本地路径。
2. 通过不回显的标准输入将完整 bundle 结果对象交给下列命令。不要把票据写入聊天、命令行参数、文件或日志。支持一次性回环交接的宿主也可使用 `receive` 替代 `save`，见[交接协议](../../stock-research/references/host-transfer.md)，无需另传 job 或 kind。
   ```text
   python -X utf8 <本技能>/scripts/mcp_inputs.py save --project <当前项目绝对路径>
   ```
3. 等待命令返回 `ready`。下载器校验 SHA-256 和资料清单后，返回 `path` 和 `version`。同一项目同版本复用缓存。材料位于项目 `xyquant-data/inputs/esg/<version>/`。授权失败时停止取数，不使用其他项目的资料。
4. 在该项目根目录运行本技能的脚本，脚本默认使用刚准备的版本。并行工作时给当前任务的子进程设置 `FUND_ESG_VERSION` 为返回的版本，避免其他任务切换。脚本读取的 JSON 及 SQLite 来自该版本目录。不同版本独立保存，不覆盖旧版已有的本地月度导入。若明确使用本地维护库，保留原有 `FUND_ESG_DB` 或 `FUND_ESG_DATA_DIR` 设置并注明统计时点。
5. 用户上传的 PDF、制度及草稿保存在各自项目中。不同客户使用不同的项目和 `--session`，勿将工作区或研究包放入公开仓库。各项数据按实际快照日期展示。
