# XYQuant 查询取数

默认使用本节；用户指定本地配置文件时继续使用原版 `analyze.py`。本入口只适配数据读取，随附五个原版脚本、分析口径、结果 JSON、图表及对话模板保持不变。

基金数据由 `query_fund_holdings_data` 提供，行业分类和指数成分复用 `query_index_allocation_data`。均使用宿主现有 XYQuant 授权，需要 `research:read`。技能不收集账号或 API key。

## 执行

使用 Python 3.10+，安装本技能 `requirements.txt`。所有命令使用 `python -X utf8`。

```text
python -X utf8 <本技能>/scripts/mcp_analyze.py compare --project <当前项目绝对路径> --fund 015679.OF --out-dir <结果目录>
```

动作及 `--scope`、`--date`、`--start`、`--as-of`、`--benchmark`、`--no-plot` 含义与 [原版入口](local-run.md) 相同。`resolve` 只确认基金及基准，`holdings` 默认季报重仓股，其他动作默认完整持仓。当前入口不接受服务器路径或用户持仓上传。

1. 每轮新研究先分别调用两个工具的 `dataset="catalog"`，通过 stdin 将各自完整响应交给插件公共接收器：

   ```text
   python -X utf8 <插件>/shared/inline_data.py begin --project <项目绝对路径> --tool query_fund_holdings_data
   python -X utf8 <插件>/shared/inline_data.py begin --project <项目绝对路径> --tool query_index_allocation_data
   ```

2. 执行研究命令。若返回 `status="needs_data"`（退出码3），原样调用返回的 `tool` 和 `arguments`。把完整响应写入返回的 `response_file`，不要只保存展示表或删改字段。随后接收：

   ```text
   python -X utf8 <插件>/shared/inline_data.py ingest --project <项目绝对路径> --tool <返回的tool> --request <返回的request_file> --response <返回的response_file>
   ```

3. 重跑同一研究命令，直到返回实际结果或明确错误。脚本按分页链接收齐全数据并固定版本；不要把 `needs_data` 解释成无持仓。参数错误、授权失效或版本变化时先处理实际错误；源版本变化重新查询目录，禁止拼接不同版本。其他客户端传回相同 JSON 即可，不依赖操作系统专用程序。

4. 按 `result_path` 读取原版结果，使用实际 `chart_path` 和原版输出模板交付。未生成图表时如实说明图表状态，不构造附件路径。

## 取数范围与维护

- `funds` 返回匹配基金及原始初始份额关联记录；同名、冲突和份额映射仍由原版代码判断。`values_json` 内是原始字段对象，不是分析结论。
- `full_dates` / `heavy_dates` 返回实际披露代码的报告期、信息发布日期组合。客户端按原版标准报告期及整期已披露条件选择所需期数；之后仅查询对应期的 `full_holdings` / `heavy_holdings`。不以服务器最新文件日期代替实际报告期。
- 行业数据按相关股票和同月快照查询；指数按全成分页查询。季度披露区间、未分类、港股代码、权重校验和超低配计算继续使用原版函数。无法覆盖的基准交付基金侧结果，不静默替换基准。
- 查询缓存位于项目 `xyquant-data/inputs/fund-holdings/queries/` 和共享 `xyquant-data/inputs/index-allocation/queries/`，每轮通过新目录确认授权及版本。同版本查询可复用；目录过期或版本变化清理旧查询缓存。
- 原始行只在本次临时目录转换为原版可读的小型 Excel/Parquet，执行或待取数返回后自动清理，不复制全库，也不按每次分析永久保存一份基础数据。结果目录沿用原版设置。
- 服务器只保存和查询发布的数据，不运行基金配置分析、不生成下载压缩包。原数据文件更新后自动产生新版本；接口字段保持一致时无需改技能。
