# 期货研究数据与本地计算

四个期货 Skill 共用 `query_futures_data` 和本目录上一级的计算代码。使用当前宿主的 XYQuant 授权，权限为 `research:read`；未连接时按 [登录技能](../../../skills/xyquant-login/SKILL.md) 使用宿主授权入口。用户不需要服务器账号、SSH 或行情接口账号。

## 两种取数方式

执行这四个 Skill 的分析时，按下文显式使用 `dataset="bundle"` 下载完整数据；计算按下文命令和口径在本地执行。不要用直接查询的分页结果替代 Skill 的基础数据包。

用户仅通过 MCP 查询原始数据时，选择具体数据集，工具直接返回数据行，不生成下载任务。可用数据集为 `crowding`、`member_positions`、`member_status`、`indicator_gaps`、`market_board`、`spot_prices`、`basis_history`、`strategy_nav`、`strategy_signals`、`strategy_attribution`、`calendar`。先用 `catalog` 查看必需参数。明确要求下载时也可直接申请 `bundle`。服务端按参数选择方式，不判断调用是否来自 Skill。

直接查询默认最新实际数据日；可传 `date` 或 `start/end`（区间最多366日）。每页默认50行、最多200行，沿用原筛选条件、`data_version` 与 `next_offset` 翻页。源表里的净值、方向标签、贡献明细和快照指标按原值提供；分位、策略比较和套利配对仍由 Skill 本地计算。

## 取数

1. 每次新的分析任务调用 `query_futures_data(dataset="catalog")` 确认当前批次、数据截止日和数据版本。目录查询不生成下载包，不把发布日期称为行情日期。
2. 用本次 `data_version` 检查本地数据：

   ```text
   python <插件目录>/shared/futures/transfer.py status --project <当前项目绝对路径> --data-version <本次版本>
   ```

   返回 `ready` 即可复用。缺失、版本变化、过期或损坏时再下载。一次分析的后续追问沿用已验证且未过期的同批数据；明确查询最新数据时重新查目录。
3. 调用 `query_futures_data(dataset="bundle", data_version=<本次版本>, request_id=<UUID>)`，随后仅传 `job_id` 用同一工具轮询，直到实际返回 `ready`。网络重试沿用原请求编号；版本变化或到期后查询目录并换新编号。
4. 将完整 ready JSON 通过可信、不回显的 stdin 交给：

   ```text
   python <插件目录>/shared/futures/transfer.py save --project <当前项目绝对路径> --job <任务ID>
   ```

   凭据不进入聊天、命令行参数、日志或文件。需要回环交接的宿主可用 `receive` 替代 `save`，沿用[现有交接方式](../../../skills/stock-holding-diagnosis/references/host-transfer.md)。必须等下载器返回 `ready`。
5. 下载器校验包、文件、批次和有效期，保存到 `xyquant-data/inputs/futures/current/`。四个 Skill 直接读取这一份数据；更新替换受管理的数据目录，不为每个任务复制基础数据，临时 ZIP 下载完成后删除。

服务器按批次共享固定一小时的下载包，访问不续期，到期后台清理。新批次立即可查询；原始研究数据不因缓存清理而删除。包内保留原数据文件和目录结构，发布清单仅移除维护者的本机路径元数据。

## 本地运行

Python 3.10+；依赖见 `shared/futures/requirements.txt`。使用现有满足依赖的 Python；缺依赖时说明所缺内容。计算读取本次授权数据，不访问外部行情，不把参数或用户代码上传服务器。

```text
python <本Skill目录>/scripts/run.py <动作> --project <当前项目绝对路径> --params <JSON对象>
```

参数 JSON 只有研究参数，可按宿主平台正确引用；没有额外参数时省略 `--params`。例如 `crowding` 的参数为 `{"symbol":"M","windows":[60,120,250]}`。

| 动作 | 参数与默认值 |
|---|---|
| `crowding` | `symbol` 必填；`date` 可选；`windows=[60,120,250]` |
| `heatmap` | `symbol` 必填；`date` 可选；`lookback=10`、`scope="dominant"`；`contract` 可选 |
| `member_pair` | `symbol`、`member_a`、`member_b` 必填；`date` 可选；`lookback=10` |
| `signals` | `strategy="all"`，可选 `equity/commodity/bond`；`date` 可选 |
| `compare` | `start/end` 可选；`window=60`；`weights` 可选，顺序股指/商品/国债 |
| `attribution` | `strategy="commodity"`；`dimension="instrument"`，国债另支持 `factor`；`start/end` 可选；`window=60` |
| `basis_history` | `symbol="IF"`；`start/end` 可选 |
| `board` | `date` 可选；`annualization="calendar365"`、`vol_window=60`、`min_days=5` |
| `pairs` | `board` 的参数，以及 `mode="calendar"`、`basis="adjusted"`、`cost_bps=1`、`total_notional` 可选、`top_n=10` |

脚本返回 JSON。`ok=false` 时按实际错误处理，不编造结果；成功后按对应 Skill 的原有口径组织回答。`image_path` 是用户电脑上的绝对路径：展示该图片。`heatmap` 仍只展示热力图；`compare` 展示数值与净值图，其他解释和输出口径按各 Skill 正文。生成文件位于 `xyquant-data/results/futures/`，可直接交给用户；不写入插件安装目录。

真实合约日期限于目录返回的 `board_dates`。会员净持仓的可用日期和窗口以实际文件为准；数据未覆盖时说明需要补充发布，不调用外部接口或用图片反推数值。一次计算固定一个批次。
