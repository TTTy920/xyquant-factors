# 条件收益兼容命令

客户入口为 `stock-timing conditional-return`，原 `conditional_return.py` 的 `parse`、`run` 和配置继续可用。

用户问“符合 X 的股票，历史上之后 1/5/20/60 个交易日表现怎样”时使用。先与用户确认因子的原单位和方向、历史原池、条件与得分边界、信号窗口及数据截止日。没有历日数据就只给当前名单或交接 MCP 补真实历史，不可用今日名单、近一期成分或季度截面回填逐日数据。无需在本技能输入任何凭据。

1. 将用户的条件转为本地、可审计的闭合规则。若示例句式可表达，用下列 `parse` 命令；否则展示支持的结构化 JSON 并请用户确认条件、逻辑和缺失策略。歧义（例如“表现好”）不可直接猜阈值、因子或单位，也不要把用户文本当作表达式执行。
2. 准备已授权的历史逐日数据和独立交易所日历；核验点时可用性、历史池和文件 SHA256。仅有观测日的导出需要用户明确同意 `allow_observation_only: true`，并将结果标为描述性历史观察，不得称 strict PIT。`snapshot` 只输出同日候选，不能转成历史收益输入。
3. 使用下列 CLI，检查 `metadata.json` 的覆盖和 `report.json` 的有效分母，再打开 `report.html` 或 `report.xlsx`。串联时给出因子变化候选路径与本次相似候选 `metadata.json` 的项目相对路径；评价截止传信号期末和最终估值日（同日只传一次，`as_of` 为后者）。对话以 `dialogue.md` 为据：给出两级实际规则、范围、证据或未知，并列每次／每股首次／冷却 5 交易日的触发数、股票数、重复率、有效分母、截尾与缺价、日期块与区间限制、后成熟组贡献。不得只挑有利口径；配对对照与贡献分解都不是因果估计。

```bash
python -B plugins/xyquant/skills/conditional-return/scripts/conditional_return.py parse --text "FloatCap 位于最高 30% 且 FloatCap 分位较 5 交易日前上升至少 2 个百分点"
python -B plugins/xyquant/skills/conditional-return/scripts/conditional_return.py run --project . --config plugins/xyquant/skills/conditional-return/examples/float-cap-observation.json --out xyquant-data/results/float-cap-example
```

第二条使用 XYQuant 项目现成的本地共享数据；独立安装时换成客户自己的项目相对路径，见 [参数、样本和审计口径](usage.md)。结果路径必须为新的项目内目录，输入和输出禁跨目录链接；数据只在授权环境使用。包括非私有原池，也不可擅自上传数据或结果。不给收益预测、保本、概率承诺或买卖建议。
