# 本地架构、可信元信息与MCP取数

当前分层：ExcelAdapter只读表头／日期与原值；build_data标准化并校验后建SQLite；DataStore只读提供规范化数据；Engine做确定性筛选排序／比较；analysis做已授权描述统计；interaction与SKILL组织明确参数／上下文；export生成本次结果的JSON/CSV/标准xlsx/PNG/HTML。不改变归因模型。

DataStore为本项目Python协议，不是兴业MCP工具。方法为metadata、funds、observations(codes,periods,metrics)、manager_snapshot(code,period)、manager_matches(code,period,name)、close。Engine可注入替代Store，查询层不需了解真实MCP调用名称。

metadata至少提供version、periods（收益报告期）、manager_periods（实际快照日期）；可提供latest_contribution_period、latest_manager_snapshot，若提供必须与各自日期集合max一致。SQLite旧库缺manager_periods时只读真实快照表取得日期，不用配置日期或收益期猜经理日期。默认值不依赖“某个数值最近有效”，最新缺失不自动向前填补。

funds返回code/name/category/inception。观察返回code/period/metric/value/raw_value/raw_type/raw_state/status/raw_field/sheet/cell/number_format/raw_xml/version；经理返回code/period/names/raw_value/raw_type/status/sheet/cell/number_format/version或None。Python原生类型明确区分布尔与数值，研究不可用不变成0。引擎拒绝混合源版本及布尔被标为可用数值。远端无Excel位置时必须明确缺少并保留真实来源引用，不编造位置。

构建校验样本量、两表基础信息／日期、经理日期及源SHA；新库完整性校验后才成为候选。bootstrap更新写新路径，旧库不变、返回previous_data_version，不自动激活。当前3117样本预期、纳入代码／分类、TopN与导出上限继续可配置。新增报告期无需修改固定日期或列号。

XYQuant MCP 的 `query_fund_return_data` 提供当前授权原始工作簿的目录、版本及限时下载凭据。使用者取得完整 Excel 后，由原版 ExcelAdapter、build_data、SQLiteStore 和 Engine 在本地完成后续工作；不替换 Store 的数值字段、状态、快照与版本契约。具体调用和本地初始化见 [mcp-data.md](mcp-data.md)。数据更新继续遵循原版候选库核验流程，服务器不执行研究计算。
