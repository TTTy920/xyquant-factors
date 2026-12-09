# XYQuant 原始数据获取

使用当前宿主已授权的 XYQuant MCP，所需权限为 `research:read`。用户明确指定已有授权 SQLite 或 Excel 时继续使用该数据源；否则通过以下入口获取当前原始工作簿。需要连接时使用宿主 MCP 授权入口，不在技能中保存账号、API key 或长期令牌。

1. 调用 `query_fund_return_data(dataset="catalog")`，读取当前工作簿的版本、大小及 SHA-256。
2. 调用 `query_fund_return_data(dataset="workbook", version=<目录返回的版本>)`，取得原始 Excel 的限时下载凭据。数据更新后重新读取目录；凭据过期重新获取。服务器直接读取原始 Excel，不建查询库、不计算研究结果、不创建临时压缩包。
3. 将完整响应 JSON 作为数据，通过可信、不回显的 stdin 交给下载器：

   ```text
   python -X utf8 <本Skill>/scripts/mcp_inputs.py save --project <已有项目绝对路径>
   ```

   不把票据放进聊天、命令行参数、日志或文件。支持插件单次回环交接的宿主可用 `receive --project ...`；协议见 [交接说明](../../stock-holding-diagnosis/references/host-transfer.md)，命令替换为本技能的 `mcp_inputs.py receive`，不带 `--kind` 或 `--job`。等待实际 `ready`，HTTP 202 只表示接受交接。
4. 下载器返回原始工作簿的本地 `path` 和 `version`，文件保存在项目 `xyquant-data/inputs/fund-return/固收+收益拆分-mcp.xlsx`。同版本校验通过时复用，更新时替换该受管理工作簿；不会按每次查询复制一份，也不使用其他项目或账号的缓存代替本次授权。来源记录不含凭据。
5. 数据处理继续使用原版 `bootstrap.py`。同一源版本只建一次本地 SQLite，建议路径为 `xyquant-data/inputs/fund-return/derived/<version>/contributions.sqlite`，先创建其父目录。用户已要求开展该研究时，本地初始化属于任务范围，不重复请求授权：

   ```text
   python -X utf8 <本Skill>/scripts/bootstrap.py --db <本版本SQLite路径> --excel <返回的path> --mode initialize --authorize-build
   python -X utf8 <本Skill>/scripts/query.py --db <本版本SQLite路径> --request-file <明确的查询JSON> --output <本次结果JSON>
   ```

   已有同版本授权库直接查询 `action=metadata`，确认其 `data_version` 与所选工作簿版本相同；无需重建。版本变化时遵循原版 `bootstrap.py --mode update --previous-db ...` 的候选库核验流程，保留旧库，不自动切换活动版本。样本数变化不自动放宽配置。只在源版本更新时准备新候选库，不为每次查询建库或复制基础数据。

6. 按 SKILL.md 与原有规则运行 `query.py`、`interaction.py` 和按需 `export.py`。基金代码、原始比例、布尔、缺失、成立前状态、期末经理快照与来源位置全部由原版代码读取保留。基金识别、筛选排序、比较、描述统计及 HTML/Excel/CSV/图表交付在本地执行。

显示名称为“基于利润表的固收+基金收益拆分”；本技能查询的是源表已经提供的六项收益贡献，不从缺失的原始利润表科目重新估计归因，也不把股票与债券贡献之和解释为基金总收益。
