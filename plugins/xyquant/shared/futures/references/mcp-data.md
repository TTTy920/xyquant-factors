# 期货研究数据与本地计算

五个期货 Skill 共用 `query_futures_data` 和本目录上一级的计算代码。使用当前宿主的 XYQuant 授权，权限为 `research:read`；未连接时按 [登录技能](../../../skills/xyquant-login/SKILL.md) 使用宿主授权入口。用户不需要服务器账号、SSH 或行情接口账号。

## 按需直接取数

沿用当前宿主的 XYQuant MCP 授权。每次新的分析任务先调用 `query_futures_data(dataset="catalog")`，将完整响应交给：

```text
python <插件目录>/shared/inline_data.py begin --project <当前项目绝对路径> --tool query_futures_data --catalog <目录响应JSON文件>
```

也可省略 `--catalog`，通过 stdin 传入完整响应。目录查询不生成下载任务。未连接时按[登录技能](../../../skills/xyquant-login/SKILL.md)使用宿主授权入口。

随后运行下文的本地动作。取数与计算按以下循环进行，直到返回 `ok=true`：

1. 若动作返回 `status="needs_data"`，按它给出的 `tool` 和 **完整 `arguments`** 调用 MCP。不要改筛选条件或略过分页。
2. 将工具完整原始 JSON 响应原样保存到返回的 `response_file`。使用宿主提供的响应转存能力，不手工重写数值、不只保存展示摘要。
3. 运行：

   ```text
   python <插件目录>/shared/inline_data.py ingest --project <当前项目绝对路径> --tool query_futures_data --request <request_file> --response <response_file>
   ```

4. 重新执行相同动作及参数。脚本会继续提出下一页或下一张必要表的查询，资料齐全后才开始计算与绘图。`needs_data` 的退出码为3，表示等待取数；实际失败为2。若返回的是目录请求，先执行本节的 `begin`。

每页最多200行；历史区间由脚本拆成不超过366日、互不重叠的查询。一轮固定 `data_version`，逐页核对筛选条件、列、总行数和翻页链。版本变化或授权失败时停止，重新查询目录后继续；不得拼接不同版本或用不完整数据计算。

工具只返回数据，不生成 ZIP、下载任务或下载链接。必要的查询行保存在项目 `xyquant-data/inputs/futures/queries/`，供本地计算复用；完整响应接收后删除交接文件。缓存一小时内可复用，新任务仍需核验目录，版本变化时替换受管理的缓存。五个期货 Skill 共用查询缓存。原脚本需要的输入表在 `xyquant-data/inputs/futures/queried/` 转换为一份本地读取格式，替换而不按任务累积。会员品种及别名由当期 `universe` 提供。滚贴水和对冲助手另取 `adjusted_history`，指定股指时只取该品种的合约历史。拥挤度查询该品种指标和日历，热力图查询该品种会员序列，合约分析查询快照及现货，策略比较查询相应策略表。收益归因按原规则取所选策略的完整净值和贡献历史，先逐日对账，再选研究区间。

## 本地运行

Python 3.10+；依赖见 `shared/futures/requirements.txt`。使用现有满足依赖的 Python；缺依赖时说明所缺内容。计算读取本次授权数据，不访问外部行情，不把参数或用户代码上传服务器。

```text
python <本Skill目录>/scripts/run.py <动作> --project <当前项目绝对路径> --params <JSON对象>
```

参数 JSON 只有研究参数，可按宿主平台正确引用；没有额外参数时省略 `--params`。例如 `crowding` 的参数为 `{"symbol":"M","windows":[60,120,250]}`。

| 动作 | 参数与默认值 |
|---|---|
| `universe` | 无参数，读取当周品种、别名及商品成交排名 |
| `diagnose` | `symbol` 必填，支持中文名、别名或代码，`date` 可选，`windows=[60,120,250]`，同时返回10日热力图和解读 |
| `roll_hedge` | `symbol="all"` 或单个股指，`date` 可选，`min_days=5`，`notional` 为可选的现货名义敞口（元） |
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

真实合约日期限于目录返回的 `board_dates`。会员净持仓的可用日期和窗口以实际查询结果为准；数据未覆盖时说明需要补充发布，不调用外部接口或用图片反推数值。一次计算固定一个批次。
