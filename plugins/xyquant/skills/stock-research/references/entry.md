# 个股研究命令

下文 `entry.py` 代表 `plugins/xyquant/skills/stock-research/scripts/entry.py`。`<输入目录>` 替换为项目内 `xyquant-data/inputs/stock-research` 的绝对路径。相似股配置和报告目录使用项目相对路径。完整选项见各入口 `--help`、[股研用法](usage.md)和[相似度用法](../../stock-similarity/references/usage.md)。

| 操作 | 命令示例 |
| --- | --- |
| 画像计划 | `python -B entry.py profile plan --project D:/项目 --request "<输入目录>/direct-request.json" --context "<输入目录>/context.json" --snapshots "<输入目录>/snapshots.json"` |
| 轻量诊断 | `python -B entry.py diagnosis --project "<项目>" --stock "<证券代码>" --as-of 2026-12-18` |
| 完整研究 | `python -B entry.py research run --project D:/项目 --request "<输入目录>/direct-request.json" --context "<输入目录>/context.json" --snapshots "<输入目录>/snapshots.json" --jobs "<输入目录>/jobs.json"` |
| 原榜追溯 | `python -B entry.py trace run --project D:/项目 --request "<输入目录>/trace-request.json" --context "<输入目录>/context.json" --snapshots "<输入目录>/snapshots.json" --screen-metadata "<原榜路径>" --screen-sha256 <规范化榜单摘要>` |
| 单日相似股 | `python -B entry.py daily --project D:/项目 --config similarity-snapshot.json --output results/peers --allow-observational` |
| 历史相似股 | `python -B entry.py history --project D:/项目 --config similarity-daily.json --output results/history --allow-observational` |

`profile`、`research` 和 `trace` 的默认动作是 `run`。原榜追溯默认使用画像模式，请求或 `--mode full` 可同时做诊断。入口、请求文件及显式模式须一致。画像加诊断走完整研究，追溯加诊断走 `trace --mode full`。有管理式股研因子任务清单时，可用 `diagnosis run --request <请求> --jobs <任务清单>` 复用同日缓存。完整研究的归因下载与新闻在计划中为按需项。

## 多轮参数

明确说「沿用任务 X」后，只读取该任务显式指定的参数快照。JSON 顶层是业务参数对象。快照由调用方选定，无最近任务回退。示例仅沿用日期和诊断标的，在本轮重申项目与所需证据。

```sh
python -B entry.py context diagnosis --previous previous-task.json --overrides this-turn.json -- --project "<项目>" --stock "<证券代码>"
```

例如前次参数为 `{"stock":"000001.SZ","as_of":"2026-12-18","strategy":["300增强"]}`，覆盖文件为 `{"strategy":null}`。结果沿用基准日、换用本轮股票、清除前次策略限定，诊断使用原默认策略。优先级为本轮 CLI、本轮覆盖 JSON、明确选定的前次文件。合并后在 stderr 回显实际业务参数与覆盖字段，保留引擎 stdout 格式。JSON 的 `null` 清除旧业务字段，`false` 或 `0` 保留为显式值并按本操作类型校验。日期字段须为 ISO 日期字符串。

各操作可继承的字段为：

- `profile`：`as_of`。
- `research`、`full`、`trace`：`as_of`、`strategy`。
- `diagnosis`：`stock`、`as_of`、`strategy`。
- `daily`：`expect_date`。 `history`：`expect_start`、`expect_end`。日期是对本轮配置的断言，改变区间时须提交匹配的新配置。
- `compare`：`date`。

项目及配置路径、输出、授权、私有池名单、候选与榜单证据、MCP 任务与票据一律由本轮提供并重新校验。结构化字段有类型约束，策略仅接收预置策略名，诊断代码仅允许单只股票，同行名单通过本轮 CLI 指定。

## 同行对照

```sh
python -B entry.py compare --project "<项目>" --bundle results/peers --metadata-sha256 "<metadata.json文件摘要>" --version 1.0.0 --security-scope authorized_a_cdr --date 2026-12-18 --peer "<同行代码1>" --peer "<同行代码2>"
```

`--peer` 可重复，最多 30 个公开证券代码。输出保留当日参考池计数、各因子有效分母，以及指定同行的原分、排名、入选状态、因子原值与差值。原榜无该证券时标记 `outside_original_pool`，在池但无法打分时标记 `unscored`。对照不会重排或重算报告。若要比较原池范围外个股，请用新的研究口径另行授权和出榜。私有报告禁止用于对照和下游交接。

## 相似股默认规则与交接

- `daily` 只接收 `snapshot` 单日配置。`history` 接收 `daily` 区间配置。要求 `start <= end <= as_of` 且截止日不得晚于上海当天。原引擎按日期及最晚可用判定处理。
- 不填证券范围时保留兼容默认 `authorized_a_cdr`。`ordinary_a` 排除 `689*.SH`。串接须遵循上游范围及规则版本，不能混接。
- 必须本轮显式开启 `--allow-observational`。原始权重距离 `raw_weights` 要求 `matching_mode=complete`，且所有配置权重维度都可匹配；整维缺失、低覆盖或被剔除时该行不给分。部分匹配使用 `normalized_weights`。
- 私有自选池仅可显式 `--private-local`，结果留在本机。授权候选按原格式提供 `metadata.json`、`candidates.csv` 和证据文件，可送 `stock-selection` 的 EP5 异动，再送 `conditional-return`。交接先核对授权、来源版本、证券范围、日期轴和摘要。

## 旧调用

`entry.py stock-research <原 research.py 参数>`、`entry.py stock-similarity <原 similarity.py 参数>` 保留原参数、stdin、stdout 及退出码。`entry.py plan|run|save|receive` 按原研究命令执行。既有独立诊断自动化可继续调用同目录的 `diagnosis.py`。

运行依赖包括现有 `stock-research/scripts`、`stock-similarity/scripts`、`stock-similarity/requirements.txt`、相似股用法及示例、插件 `shared/entry_context.py`、`shared/security_scope.py`、共享数据与候选证据模块，以及原画像引擎引用的下载、归因及因子脚本。两套现有引擎分别保留原研究包、相似度包和候选摘要的重放格式。
