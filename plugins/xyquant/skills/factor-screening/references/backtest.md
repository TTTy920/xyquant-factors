# 组合历史回测 V2.0

例如：“2025 年一季度，在中证500里筛流通市值原始分位至少 20，ROE_TTM 与 EP_TTM 各占一半、越高越好，取前 20。周调仓，下一交易日收盘成交，等权持有，买入 5 bp、卖出 10 bp，比较中证500全收益。”宿主按目录规范确认因子 ID 和方向，写入原选股规则和[回测配置](../examples/backtest-config.json)。不要猜测同义因子、价型、基准口径或有歧义的日期。自选名单、规则、账本及持仓只留在客户项目内。

原规则的 date 字段保留给单日选股；区间模式由配置 start、end 确定计价窗口。top 同时是目标持仓槽位数。共同有效数不足则停止；已满足最低样本而没有过筛股票时，目标变成现金。缺条件或打分因子值的股票按单日内核规则处理，分母、同分候选、筛选原因与拟交易日期均见 signals.json。

## 运行方式

用 Python 3.10+，解压插件，安装本技能 requirements.txt。宿主写配置、调用依赖并返回中文摘要、HTML、Excel 和 CSV。以下 PowerShell 命令也可直接运行。

```powershell
python -m pip install -r "$skill/requirements.txt"
python "$skill/scripts/backtest.py" --rules "$project/rules.json" --config "$project/config.json" --cache "$project/history/manifest.json" --out "$project/result"
```

### 严格时点缓存

使用可信的授权历史输入或自带行情。供应方须提供能核查的时点证据；观察日期、回填值、档案日期或仅有日期标签不证明何时可交易。授权数据与客户数据可组合，每个来源各自固定版本和摘要。引擎读取缓存后离线运行，禁止访问网络。

缓存目录中的 manifest.json 使用 schema=screen-backtest-v2.0，origin 取 customer 或 authorized_mcp。coverage 包含 start、end 和 complete=true。documents 对象按下表命名，每份文件规定 file、sha256、source、version。file 只接受同目录 UTF-8 CSV。日期使用 YYYY-MM-DD，available_at 使用带明确时区的 ISO 8601。数值缺失保留空项，代码用六位数字加交易所。供应方的时点证据应随来源清单留档。

| 文件键 | CSV 字段 | 特殊清单字段 |
| --- | --- | --- |
| calendar | date | 日期须严格升序，含期后至少一个实际交易日用于判断周期边界 |
| market | date,code,close,open,vwap,buy,sell,settlement | adjustment_basis、verified_prices（受支持价型列表）、trade_status_scope（side_specific 或 suspension_only） |
| factors | date,code,factor,value,observation_date,available_at | date 为使用该观测值的信号日 |
| universe | date,code,effective_date,available_at | pool_type、指数模式的 pool_name、effective_history=true。逐信号提供完整历史在市池或当期指数成份 |
| industry | date,code,label,effective_date,available_at | kind 对应规则。明确选择行业快照时供应数据；auto 可选，缺标签归未知 |
| benchmark | date,level | name 对应配置 benchmark，basis 声明价格、全收益或其他口径。供应方覆盖不全时全期基准和相对指标留空 |

market 的买卖布尔值用 0/1，按该日指定成交价型的可交易状态提供，开盘或 VWAP 需相同复权基准并声明各自真实交易价格。平均价只有经核验是成交额除以成交量并对齐相同成交区间和复权基准时才可标 VWAP。缺成交价、持仓估值价或交易标记会拒绝运行；被明确标为不可成交的订单保留现金或原持仓。可选 buy_reason、sell_reason 会写入受限委托记录。可选 delisted 用 0/1 指出已确认的退市，持仓股缺结算即逐股逐日拒绝发布结果。可验证的退市结算使用每复权份额结算价，允许明确为 0；同日买卖状态均为 0。未确认退市且持仓估值缺失时按缺价拒绝，不猜测结算或补零。

对于有提供真实可得时间的授权因子，先运行 backtest_mcp_cache.py plan 导出全截面请求。计划生成 UUID，因子按单因子批量导出，日期额度由账号确定，网络重试复用同一 UUID。就绪后由已授权宿主按 [RankIC 历史因子接收链](../../factor-research/references/usage.md) 保存单因子包。向 backtest_mcp_cache.py import 提供 --project、--jobs、--availability、--out、--version。jobs 每项给 job、sha256、factor、start、end，availability CSV 是供应方核验过的 date,factor,observation_date,available_at 映射，date 表示要使用该观测的信号日。工具返回文件 SHA-256 和授权范围，可交给 factors 清单项。观测标签不直接转换为可得时间。

### 明确选择历史观察模拟

该路径使用账户授权的历史因子及指数快照标签，因子严格取信号前一交易日的观测标签，指数使用严格早于信号日的最近实际快照标签。财报历史修订、发布时间、月内调整与正式生效均未知。只模拟按复权收盘交易，默认次日收盘，交易细节由正价格和历史在市做代理，无法确认停牌、涨跌停及退市结算。通过对话明确选择该模式后才执行。

1. **历史观察因子（通用因子通道，无 Range 断点）**：已有健康本地因子缓存（可用 `factor-download/scripts/download.py status` 复核）时直接复用，不重复导出。缺缓存时由授权宿主按上述计划批量申请历史观测，可按因子或按不重叠日期段拆分，经 `factor-download/scripts/download.py` 保存原始导出 ZIP 或 Parquet（`grant_expired` 时宿主用 `get_export(job_id=..., include_download=true)` 仅刷新原任务票据，仅任务过期才以新 UUID 重建；403 停止）。从就绪回执自动提取 `id`、`status`、`origin`、`bytes`、`sha256`、`selection` 及可用的 `source_versions` 到 `{"jobs":[...]}`。原始 `get_export` 的票据和下载 URL 只经非回显交接，禁止写入清单、日志或对话。所有历史观测导出省略客户代码过滤；自选规则本地交集。
2. **指数池快照**：查询 `query_index_allocation_data` 的 `indices`、`index_dates`、`constituents`。固定版本并完整翻页，`constituents` 页可按 `date` 分组或按区间连续分页。保存对象键 `indices`、`index_dates`、`constituents`；需含起始形成日之前的快照。规则行业用 `off` 或 `auto`，指定长期行业需走严格时点路径。
3. **三表市场包（分段续传通道；已有合规本地三表或已核验 `market_project` 时无需下载）**：只有 MCP 的项目且尚无已核验市场目录时，由**宿主**调用 `query_rankic_data(dataset="catalog")` 固定版本，再以 `dataset="bundle"`、目录版本和新 UUID `request_id` 请求三份市场数据（提交响应丢失时复用原 `request_id` 查询，避免重复导出），仅传 `job_id` 轮询至 `ready`。宿主将完整 `ready` 业务对象经非回显 stdin 传给 `python "$skill/scripts/backtest_market_bundle.py" save --project "$project"`（可加 `--job <任务ID>` 绑定）；同机 OpenCode 支持 [单次回环交接](../../stock-research/references/host-transfer.md)，使用 `backtest_market_bundle.py receive --job <任务ID> --project "$project"`（不带 `--kind`）。**CLI** 校验授权任务、下载并校验 ZIP 摘要与三张独立数据清单后安装到 `xyquant-data/mcp-cache/backtest-market/<任务ID>/market-project`，返回 `ready` 与 `market_project`；不需要客户预制 PIT 文件。持有已授权、已核验的扁平市场目录或此前已返回的 `market_project` 时可直接复用，无需重复导出。若账户仅能查目录却无文件导出权限，说明缺失项，停止输出净值。
   - **健康缓存与断流重试**：同一任务重跑有效 `ready` 时，CLI 复核 `market-receipt.json` 与三表清单一致后零 GET 返回 `ready`；缓存冲突则报错拒绝。分段默认 16 MiB，环境变量 `XYQUANT_RANGE_MIB` 可调为 1–256 的整数。单次运行内遇断流或 408/429/5xx 最多自动重试 3 次，从已提交完整分段续传；耗尽后截去未提交尾部、保留已提交前缀并返回 `code="network_error"`（退出码 2）。宿主在票据仍有效时直接用原项目与原命令重试，不重新导出。
   - **同任务刷新票据与快照过期重建**：下载返回 `code="grant_expired"`（票据到期或 HTTP 401/410）时，**不重新发起导出**；已授权宿主用 `query_rankic_data` 只传原 `job_id` 重新查询一次获取新票据。仅当查询返回任务或快照确已过期（如 410/404 `expired`）时，才重查目录并按原版本（或目录最新有效版本）与数据集用**新 UUID `request_id`** 申请同一包。核对版本、快照标识、清单摘要、对象标识、字节数和整包 SHA-256 后，通过原非回显通道在同一项目重跑原命令（新任务需更新 `--job`；新快照即便 `data_version` 未变也可能变包，CLI 绝不跨对象拼接）。
   - **旧版断点、回退与停止边界**：同对象有效断点可继续续传；对象身份改变或损坏的前缀由 CLI 丢弃后从 0 重取；服务端忽略 Range、强 `If-Range` 失配返回 200，或返回合法 `416`（`bytes */<total>`）时，CLI 自动清旧标记并回退从 0 完整接收 200。收到 `code="permission_denied"`（403）或撤权时立即停止。宿主无法续权或再次到期时保留项目和任务编号，提示用户恢复原 MCP 授权连接后重试，禁止索要、打印或记录凭据。CLI 不自行续 OAuth。

```powershell
python "$skill/scripts/backtest.py" --rules "$project/rules.json" --config "$project/config.json" --observation-project "$project" --market-project "$marketProject" --factor-receipts "$project/receipts.json" --snapshots "$project/snapshots.json" --out "$project/result"
```

全 A、自选池省略 `--snapshots`。缺所选基准净值时仍可查组合绝对账本，基准净值和相对指标全部留空。`backtest.py` 本身纯离线运行，不直接发起网络下载。

失败阶段（如 `network_error`、`grant_expired`、`checksum_mismatch`、`market_bundle_invalid`）不会安装或发布新市场目录，完整旧缓存可继续原样重放；未通过校验的临时文件和下载票据不会进入最终缓存或报告。

## 调仓定义与交付

- daily 每个交易日；weekly 自然周；monthly 自然月；quarterly 自然季度。biweekly 以 1970-01-05 周一为锚点，连续每 14 个自然日一块。每组最后实际交易日形成信号，节假日依真实日历。2024-12-23 至 2025-01-05 的真实末交易日为 2025-01-03。2025-01-10 位于下一组中间。every_n 从起始日后首个交易日开始计数，于第 N、2N 等日形成信号。
- 成交延迟按实际交易日，默认 delay=1 且 price=close。到期日落在请求窗外则保留未执行信号标记。起点以现金入场，终点按收盘估值，不强制清仓。配置只支持等权槽位与买卖费率，复权单位小数成交；金额按成交记录扣费，持仓中间随市值自然漂移。ties=cash 对跨界同分留空；ties=code 明确选择后按规范代码排序补足截点。
- daily.csv 是逐日资金及相对净值，positions.csv 是收盘持仓，trades.csv 是成交和结算，performance.csv 是全期、近期、分年分月收益与风险。使用 report.html 离线查看，backtest.xlsx 为同一账本，report.md 为中文摘要。metadata.json 固定规则配置、数据版本、摘要及缺失日。
- 重放把原规则、配置、输入清单与原始缓存保留，使用同一包和命令另写新目录，对照 SHA-256 和逐日数值。Excel ZIP 容器时间戳可变，验收时以表格数值为准。所有客户输出只留本地。
