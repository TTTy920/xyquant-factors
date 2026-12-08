# 统一数据访问与MCP适配

XYQuant 已按[直接取数说明](xyquant-data.md)提供 `query_fund_quarterly_reports`；完整原文经接收脚本校验导入本地 SQLite，沿用 LocalData。以下为原版接口契约，其他数据服务的适配仍按其要求执行。

当前LocalData提供标准库SQLite实现，DataSource Protocol定义latest_period、resolve_funds、get_record和candidate_records。研究逻辑不直接读取Excel；批量预处理通过同一请求Schema，查询通过索引及共享分析记录完成。

团队MCP服务确认后，新增实现DataSource的适配器，由受信工具调用层获取数据，不在Skill内硬编码地址或密钥：

| 方法 | 返回要求 |
| --- | --- |
| latest_period | 数据集最大报告期，季末ISO日期 |
| resolve_funds | 唯一基金代码、名称、类型、原始经理字段；歧义返回候选 |
| get_record | record_id、code、period、clean_text、text_hash、raw_text、数据状态、来源文件/表/单元格 |
| candidate_records | 有界候选定位及覆盖提示，不能声称观点识别或完整召回 |

MCP返回文本后重新核对SHA256、报告期和来源ID。若接口只能提供节选，不得声明entire_text=true。共享结果不能依赖基金名称、经理或持仓等外部属性。新增或修订文本按新哈希处理，不覆盖旧证据。需要写入远端缓存时，沿用本地结果校验器，在获得团队接口和写入权限后再实现。

本版不猜测团队工具名称、字段权限或服务地址；其他MCP服务的线上连接与字段映射需按各自环境确认；XYQuant只提供读取，不写远端研究缓存。接入后在授权环境核验字段映射、证据和权限。Agent原生模式可直接调用平台已连接的MCP工具，将统一请求写入本地临时文件后沿用校验/查询链路；独立模型API不是MCP的前提。
