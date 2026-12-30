---
name: portfolio-attribution
description: 在本地做 Barra 和 Brinson 组合归因，也可独立查询风格暴露、估算日周月因子收益率。全市场拟合不依赖 eligible。
---

# 组合收益归因

**持仓之外的输入只从 `<项目>/xyquant-data/inputs/datasets/` 读，不回退 MCP 原包内的其他文件。** 基础数据包括交易日历、年度市场日收益和市值，及适用的十个风格暴露、月度行业。组合、基准权重和快照可来自 MCP 或用户本地。缺数据时按实际状态说明，不换来源。

只查 Barra 暴露或因子收益率时，直接用 [Barra 本地查询](references/barra-data.md) 的 `scripts/barra_data.py`，跳过持仓和基准选择。以下流程适用于组合归因。

## 选择持仓入口

- 用户明确使用自己的组合并提供持仓：将经用户确认的本地文件放入 `xyquant-data/inputs/holdings/`，再传 `--source user --holdings <文件绝对路径>`；自带基准权重也放在同一目录。缺持仓先补充，不改用同名预置策略。复用本次对话已经提供的信息和文件。
- 用户选择300增强、xgb500增强、xgb1000增强或xgb2000增强：`--source preset`。300增强默认对应沪深300、月频；三个XGB分别对应中证500、1000、2000、周频。区间和方法沿用用户要求。
- 对象不明确时询问使用自有组合还是预置策略，一次补问缺失的名称、基准、日期、频率和持仓。默认两种方法；用户明确方法时只运行对应方法。

持仓支持Parquet、CSV、XLSX长表：`date, stock_code, weight`，也接受日期、股票代码、权重等对应列名；日期是快照日期，股票带交易所后缀，权重用小数。现金仅支持CNY、CASH、现金。入口不归一化权重、不补日期和收益。基准可选原包四个指数；客户另有基准权重时增加 `--benchmark-holdings <文件绝对路径>`，格式同持仓。其他基准需要客户提供。

**无需下载优先**：若项目 `xyquant-data/inputs/datasets/` 已具备合规且覆盖所选区间的四类基础数据（含用户自带持仓与自带基准），直接执行本地归因，不要强制发起 MCP 导出或下载；仅缺失对应数据集或需要预置持仓/基准时才按需取数。

缺少归因基础数据时，按 [扁平包下载说明](../factor-download/SKILL.md) 由宿主调用 `query_stock_data(dataset="catalog")` 读取 `attribution_inputs`，核对本地 `xyquant-data/inputs/datasets/<dataset_id>/manifest.json` 避免重复导出；对缺失数据集逐包用新 UUID `request_id` 申请 `trading_calendar`、`industry_classification`、`attribution_market`、`barra_exposures` 四个 `flat_inputs` 任务并轮询 `job_id` 至 `ready`，再分别将完整 `ready` 业务对象经非回显 stdin 交给 `python3 <Skill绝对路径>/scripts/download_data.py --project <已有项目绝对路径>`。完整传递授权任务，必须保留 `manifest_sha256`、`snapshot_id`、`server_contract`、`bundle_group`、`dataset_ids`、`data_version`、`rows` 等字段，禁止从包内补造清单摘要，也禁止合并双任务提交。CLI 校验总清单与子清单后原子安装到 `xyquant-data/inputs/datasets/<dataset_id>/`；若本地已有不同清单则拒绝覆盖并停止（需改用独立项目）。收到 `ready` 后按原流程核对本地数据集。以下原版归因包只提供持仓相关输入。

## 服务器取数与本地缓存

1. **宿主查询目录**：调用 `query_stock_data(dataset="catalog")`，读取返回的 `original_attribution`（预置持仓/基准）与 `attribution_inputs`（四个扁平基础包）。`original_attribution` 列出原版数据版本、策略与基准、频率和覆盖日期。策略展示工作簿不是持仓来源。若没有该数据类别，说明需刷新MCP连接或服务器尚未提供，不能换用现成因子收益率凑数。
2. **CLI 先查健康缓存（避免重复导出）**：对于预置原版归因包，先检查项目已有缓存，版本和清单校验值使用目录实际返回值：
   ```text
   python3 <Skill绝对路径>/scripts/download_original.py status --project <已有项目绝对路径> --data-version <data_version> --manifest-sha256 <manifest_sha256>
   ```
    返回 `ready` 就把 `data_root` 作为持仓输入，零请求复用，不重复创建导出。返回 `missing` 或 `expired` 时，由**宿主**以新 UUID `request_id` 和目录版本调用 `query_stock_data(dataset="attribution_bundle", data_version=..., request_id=...)`（提交响应丢失时复用原 `request_id` 查询，不传日期或股票筛选，但归因只使用其中的持仓、基准权重及快照），再仅传 `job_id` 轮询至 `ready`。
3. **非回显交接与 CLI 校验安装**：宿主把完整 `ready` 任务 JSON 作为数据通过不回显进程 stdin 传给下载脚本：
   ```text
   python3 <Skill绝对路径>/scripts/download_original.py save --project <已有项目绝对路径>
   ```
    沿用 MCP 授权，无需再次网页登录。宿主与 CLI 均严禁将 `download.ticket`、`download.url` 或 `Authorization` 头写入文件、日志、聊天回复或命令行参数。CLI 校验压缩包、清单和逐文件 SHA-256，返回 `xyquant-data/mcp-cache/attribution/original/` 下可复用的绝对 `data_root`。
4. **分段续传、换票与重建边界（同时适用于 `download_original.py` 与四扁平包 `download_data.py`）**：
   - **分段与断流重试**：CLI 默认按 16 MiB 分段续传（环境变量 `XYQUANT_RANGE_MIB` 可调为 1–256 整数）。单次运行内遇断流或 408/429/5xx 最多自动重试 3 次，从已提交分段续传；耗尽后截去未提交尾部、保留已提交前缀并返回 `code="network_error"`（退出码 2，stderr JSON）。宿主在票据未过期时直接用原任务、原项目和原命令重试，不重新导出。
   - **同任务刷新票据**：CLI 返回 `code="grant_expired"`（票据到期或 HTTP 401/410）时，**不重新发起导出**；已授权宿主用 `query_stock_data` 只传原 `job_id` 重新查询一次取得新票据，核对版本、快照标识、清单摘要、字节数和整包 SHA-256 未变后，通过原非回显通道在同一项目重跑原命令续传。
   - **快照过期与重新发起**：仅当 `query_stock_data(job_id=...)` 返回任务/快照已过期（如 410/404 `expired`）或服务端快照失效无法重开时，才重新查询 `catalog` 并以**新 UUID `request_id`** 申请同一数据集的新任务。重建快照即使 `data_version` 未变也可能产生新 `snapshot_id` 与新整包摘要，CLI 严格隔离不同对象断点，绝不跨对象拼接。
   - **旧版断点与回退**：v3 遗留的未完成扁平包断点（不含文件数）升级 v4 后会被隔离并从 0 安全重取，新包通过总清单和子清单校验并安装后才清理旧断点；预置包可复用同对象有效断点。服务端关闭 Range、强 `If-Range` 失配返回 200，或返回合法 `416`（`bytes */<total>`）时，CLI 自动清旧标记并从 0 完整接收 200；已安装健康缓存遇错误任务或冲突时零请求拒绝且不损坏原文件。
   - **停止边界**：收到 `code="permission_denied"`（403）或撤权时立即停止。宿主无法续权或再次到期时保留项目和任务编号，提示用户恢复原 MCP 授权连接后重试，禁止索要、打印或记录凭据。CLI 不自行续 OAuth。

即使下载包含市场数据，也不要拿它当作 `inputs/datasets/` 缺失时的替代品。客户持仓和权重留在本地，不上传；全市场横截面回归及归因全部在本地运行，不读取现成因子收益率。

## 本地执行与交付

先查看已下载数据的清单：
```text
python3 <Skill绝对路径>/scripts/entry.py inventory --project <项目绝对路径> --data-root <下载返回的data_root>
```

预置策略：
```text
python3 <Skill绝对路径>/scripts/entry.py run --project <项目绝对路径> --source preset --data-root <data_root> --portfolio 300增强 --benchmark 沪深300 --start 2025-01-01 --end 2025-02-28 --frequency monthly --method both
```

自有组合：
```text
python3 <Skill绝对路径>/scripts/entry.py run --project <项目绝对路径> --source user --holdings <用户持仓绝对路径> --data-root <data_root> --portfolio <组合名称> --benchmark 沪深300 --start YYYY-MM-DD --end YYYY-MM-DD --frequency monthly --method both
```

结果位于 `xyquant-data/results/portfolio-attribution/`；如需指定 `--output-root`，只能在该目录内选子目录。入口把自有持仓转换为权重和快照，保存在结果根 `_inputs/`，不复制基础数据；运行失败时自动清理本次临时目录并保留已有历史输入与产物。数据格式见 [数据约束](references/data-contract.md)。可运行范围取决于 `inputs/datasets/` 的基础数据和实际持仓覆盖，失败时不能填零、删除股票重配权重、缩短失败方法区间或切换来源。

### 统一执行状态、离线预检与缓存复用（RC15）

- **统一执行状态与产物核验**：`entry.py`、`attribute.py`、`download_original.py`、`download_data.py` 均向后兼容附加 `execution_status`（`xyquant-rc15-execution-status-v1`），保留全部原有命令、退出码、JSON 键与数值口径。严禁仅凭退出码 `0` 判定成功；必须同时核验 `execution_status.status`（`success` / `partial_success` / `insufficient_data` / `no_result` / `authorization_required` / `retryable_error` / `failed`）、分方法项 `items` 及本次运行产物完整性 `artifacts`（防旧报告复用、损坏、缺失或 `FAILED.txt` 残留）。
- **分方法离线数据预检**：运行前离线只读预检组合与基准持仓快照、交易日历、市场日收益/市值，以及按方法区分的依赖（Brinson 仅要求 `industry-classification`，Barra 仅要求 `barra-exposures`）。离线无法确认在线授权时标为 `authorization_state="unknown"`（不误判为拒绝）；存在缺口时仅在 `preflight.available_range` 披露可用子区间，绝不自动缩期或补零，且不以预检通过代替执行成功。
- **双方法 `partial_success`**：`--method both` 即使退出码为 `0`，只要任一方法未完成就必须明确报告 `partial_success`，仅交付真实完成的方法结果与工作表，并逐项列出未完成方法的缺口原因。
- **缓存复用区分阶段**：`inventory` 与未产出结果的失败路径仅报告 `planned_available`（`reused=false`）；实际完成归因计算并经本地流式 SHA-256 校验后才在 `metadata.json` 与 `execution_status.cache_reuse` 记为 `actual_reused`（`reused=true, verified_sha256=true`），零网络请求、不改写缓存。

完成后读取本次report.md、metadata.json及 [对话报告](references/conversation-report.md)，按原版格式在对话中交付分析和表格，Excel作为附件。partial_success只交付完整成功的方法，说明另一方法的缺口。

## 共用计算口径

- 一套数据供两个方法共用：股票日收益、日度基准、原频率组合持仓、按方法使用的风格暴露/市值或月度行业，以及交易日历。周/月收益从日简单收益连乘减1；缺一个日收益则该股票区间收益缺失，不能当作0。
- 期初股票权重分别归一化；剔除显式现金并报告；不支持负权重。只支持实际持仓快照具有的频率，不用未来持仓倒推、不给组合或基准任意 ffill。
- 行业逐股票按日期 ffill 到期初，只使用此前最近已知的分类；不能 bfill。初次历史分类之前仍缺失并报错。十风格暴露不采用行业填充规则。
- 两个方法使用同一份交易日历、相同的期初/期末和重建收益。周为周一至周日所在交易周，月为自然月；完整周期按该周期实际交易日判断。请求范围内不完整的周期排除，并说明有效交易区间。日历需额外覆盖请求前后周期以确认边界。
- 重建收益是假设期初股票静态持有一期的结果，未包含期中交易、现金收益和费用，不等于实际产品净值。累计均使用 `C_t=(1+Rb_t)*C_previous+Vp_previous*c_t` 连接，合计对应两者复利收益之差，不是净值比的几何超额。两种归因的贡献不能相加。

## 方法与解读

Barra：先从全市场选**期初十个风格均有效且流通市值为正**的股票，不读取 `eligible`。再剔除当期收益缺失的股票并报告剔除数，按流通市值平方根做带截距的横截面 WLS。不按持仓筛回归样本，不重新标准化暴露，不累加日因子收益替代周/月回归。贡献为期初相对暴露乘当期回归系数，未解释收益与重建超额核对。新旧回归样本定义不同，结果可能不同。

Brinson：配置为 `(wp-wb)*(rb-Rb)`；选股（含交互）为 `wp*(rp-rb)`。纯选股与交互另列供核对，不再加到两项合计上。基准未持有的行业以基准整体收益作为参考，配置为0，贡献计入选股（含交互），明确该约定；组合未持有的行业不归入选股。行业内选股仍可能包含市值、价值、动量等风格收益，不直接称为纯Alpha。

## 对话框报告

**固定交付格式见 [references/conversation-report.md](references/conversation-report.md)，每次归因完成后必须读取并使用。** 以本次 `report.md`、`metadata.json` 和Excel为数值依据，按照该格式直接在对话框完整呈现，不让客户另行打开文件才能看到报告，不只回复完成状态、几句摘要或下载链接。措辞随实际数据变化，结构、表格和单位保持一致；只有客户明确要求简版时再缩短。方法单独运行时仅展示该方法；失败方法说明原因，不编造结果。Excel仅为补充明细，默认不要求PDF或图像。

- 总体表现：组合、基准、频率、请求及有效区间；累计收益和超额；分期收益、正超额期数、最好/最差期。期数多于12时仅列最近12期并注明，统计仍用全部样本。
- Brinson：配置、选股（含交互）的累计贡献表和正贡献期数；主要正负行业的配置/选股拆分；解释最大贡献行业的来源和主要拖累。不要仅看行业合计就推断超低配正确。
- Barra：十风格、未解释项和总超额的核对表；十个风格的平均期初相对暴露、因子收益算术累计、累计连接贡献。用关键期的“暴露×当期因子收益”解释主要正负来源。相对暴露不是持仓比例；不以平均暴露乘累计因子收益替代真实贡献。
- 结论：明确主要收益来源和拖累，以及两种视角的一致或不同之处。结论限定在本次数据区间，不编造宏观行情原因、交易行为或因果关系；不足12期明确样本短，不能将正贡献期数外推为长期胜率。
- 明确累计贡献与单期算术求和的区别、两种归因不可相加、重建收益与实际净值的差异及失败方法。参考报告的“残差=Alpha”说法不适用于本模型，不照搬。

数字默认保留三位小数；收益率用%，贡献用百分点，暴露保留模型单位。不照搬参考报告中的年份、机构署名、数据来源或结论。参考材料仅提供分析结构，所有数字必须来自本次结果。

本入口仅做组合持仓的 Barra 与 Brinson 事后收益归因。如需因子 RankIC 与筛选交 `factor-research`；当前选股、规则净值回测、历史名单偏好学习或显式策略诊断优化交 `stock-selection`；技术信号与条件收益交 `stock-timing`；历史条件验证、对比研究与增量研究交 `quant-lab`（投资想法验证）。
