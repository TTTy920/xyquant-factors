# XYQuant 季报直接取数

只使用已连接的 `query_fund_quarterly_reports`，沿用客户端 MCP 授权。不下载整份 Excel，不配置独立模型 API；用户资料不回传。服务器提供原文，观点分析和报告交付仍执行原版流程。

## 查询顺序

1. `dataset="catalog"` 获取全库报告期、基金数量和数据版本。未指定日期使用这里的 `latest_period`，最近两期/近一年使用这里的最后 2/4 季；不能用已缓存记录推断全库最新日期。
2. `dataset="funds", query="基金名称或代码"` 查基金；名称匹配不唯一时展示候选。可以按 `fund_type="主动权益"/"固收+"`、季度和 `manager="精确姓名"` 定位。经理关联取对应季度名单。
3. `dataset="records", funds=["基金代码"], periods=["季末YYYY-MM-DD"]` 获取完整原文；也可以用 `start`/`end`，与 `periods` 二选一。每页默认 5 条，最多 20 条，响应按字节大小可能提前分页，但不截断单篇原文。
4. 按原样保存 MCP JSON，并用下述命令导入。严格沿用 `next_request`，直到为空；保存的响应必须保留完整原文，不能把对话中的截断显示另存为完整数据。若客户端工具输出被截断，缩小到每次一条并使用客户端提供的完整工具结果。
5. 对本次 `query_id` 执行 `--check` 确认范围已取全，再运行原版查询、语义分析、校验和导出。取数完整不等于观点已经分析完成；原有覆盖率与未知状态规则继续执行。

```bash
python scripts/mcp_import.py --db xyquant-data/inputs/fund-quarterly/VERSION/quarterly.sqlite --input PAGE.json
python scripts/mcp_import.py --db xyquant-data/inputs/fund-quarterly/VERSION/quarterly.sqlite --check QUERY_ID
```

VERSION、QUERY_ID 使用工具实际返回值。后续原版命令的 `--db` 指向这个库。同一版本、同一记录重复导入不会复制数据或覆盖研究结果。服务器版本变化时重新取数，不能把两个版本导入同一个数据库。

## 研究范围

- 单基金、多基金研究明确传入所需代码和完整季度范围；原版 QueryPlan 中显式写入这些 `funds` 与时间范围。不要将本地已缓存基金当作全库。
- 经理跨期、名单变化研究：先用 `dataset="funds"`、`manager` 和完整时间范围找出涉及产品并翻完目录；随后对这些代码分批（每批最多 20 只）获取该范围所有季度的 `records`，这一步不再按经理过滤。这样经理退出或共同管理变化的季度仍有原始名单可核验。
- 全池筛选：先完整获取所需基金目录和报告期记录，再按原版做分析与覆盖率统计。未分析、分析失败、无数据仍分别报告。工具不做情绪或观点分类，也不通过关键词代替全池阅读。
- 源表中的空白、0 和占位符作为缺失保留；`unavailable_periods` 表示原表不含的季度。不得用别期原文补缺。记录附带 `nearest_valid_period` 仅供原版提示最近有效期。
- 记录含 `raw_text`、`clean_text`、`text_hash`、季度经理名单和来源文件/工作表/单元格。接收脚本按原版清洗、经理解析规则重新校验。`entire_text=true` 仅表示取回完整源文本，不表示已完成观点分析。
- 服务返回 `source_preparing` 时，稍后以同一查询重试；返回 `version_changed` 时从第一页重查。不要反复扩大查询来绕过响应限制。

## 离线 Excel

仍可用原版 `prepare_data.py --input FILE.xlsx --out DATA_DIR`。A:F 为基础字段，其后两组列分别为季度经理和季报原文，报告期必须一一对应且递增；导入器自动识别季度数量。其余清洗、研究与交付规则不变。
