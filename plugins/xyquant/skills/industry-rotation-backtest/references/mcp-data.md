# XYQuant 工作簿取数

使用当前宿主已授权的 XYQuant MCP，所需权限为 `research:read`。未连接时使用宿主的 MCP 授权入口；不在 Skill 中保存账号、API key 或长期令牌。用户明确指定或已配置同结构数据源时，保留原版的本地/HTTPS 读取方式。

1. 调用 `query_strategy_research(dataset="industry_rotation", metric="catalog")`，获得当前工作簿的版本、大小及 SHA-256。不要用策略展示目录中的净值或其他行业轮动文件替代本工作簿。
2. 调用 `query_strategy_research(dataset="industry_rotation", metric="files", version=<目录返回的版本>)`，获得原始 Excel 的限时下载凭据。服务器直接读取完整工作簿，不计算、不重新导出 Excel，也不生成临时压缩包。版本变化时重新读取目录；凭据到期时重新获取。
3. 将完整响应 JSON 作为数据，通过可信、不回显的 stdin 交给下载器：

   ```text
   python -X utf8 <本Skill>/scripts/mcp_inputs.py save --project <已有项目绝对路径>
   ```

   不把票据写入聊天、命令行参数、日志或文件。支持插件现有单次回环交接的宿主可用 `receive --project ...`；协议见 [交接说明](../../stock-holding-diagnosis/references/host-transfer.md)，接收命令改为本 Skill 的 `mcp_inputs.py receive`，不带 `--kind` 或 `--job`。等待实际返回 `ready`；HTTP 202 仅表示已接受交接。
4. 下载器核对大小、SHA-256 和工作簿结构，返回本地 `path`。工作簿保存在项目 `xyquant-data/inputs/industry-rotation/资产配置-行业轮动.xlsx`。本次目录版本一致且文件校验通过时复用，更新时替换这一个受管理文件；失败不覆盖已有文件，也不静默回退旧数据。同目录来源记录不包含凭据。用户因子按原版参数读取，不复制进基础数据目录。
5. 将返回的实际 `path` 传给原入口，先检查数据覆盖，再按 SKILL.md 的原有流程执行：

   ```text
   python -X utf8 <本Skill>/scripts/rotation.py --source <返回的path> metadata
   python -X utf8 <本Skill>/scripts/rotation.py --source <返回的path> backtest --model <用户明确规则的JSON> --output <结果目录>
   ```

MCP 只提供原始工作簿。排名、权重、绩效、分组、基准、校验、图表与报告均由随包原版代码在本地执行；方法解释、用户因子接入和 HTML/Excel/对话交付遵循 SKILL.md 及原有参考文件。
