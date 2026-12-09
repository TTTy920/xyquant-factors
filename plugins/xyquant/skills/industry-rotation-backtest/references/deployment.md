# 安装、迁移和数据源配置

显示名称为“行业轮动回测”，可调用标识为 `$industry-rotation-backtest`。Skill包含指令、方法论和Python计算程序。运行环境需要Python 3.10及以上以及`requirements.txt`列出的包；无需原作者的Notebook、MCP服务或数据库。

## 换一台电脑

1. 解压分享包，把`industry-rotation-backtest`文件夹放入目标电脑的Codex技能目录，通常为`~/.codex/skills/`。其他支持文件式Skill的AI应用应按其导入方式载入该文件夹，并允许执行随附Python脚本。
2. 在所用Python环境中执行`python -m pip install -r requirements.txt`。也可以先创建虚拟环境；后续所有命令使用同一个Python。
3. 配置本地文件或云端下载地址，运行`python scripts/rotation.py --config /path/source.json metadata`验证数据覆盖、字段与规则。
4. 在AI应用可发现该Skill后，直接提出自然语言请求。下面命令均以Skill目录为当前工作目录；其他目录运行时请使用脚本绝对路径。

计算数据不打包进Skill。分享程序不等于授予云端文件访问权限；各使用者需要自己的读取授权。程序只下载文件，不上传用户因子或修改源文件。

更新已有安装时，解压新版并覆盖同名程序与参考文件，保留个人 `source.json` 和环境变量。重新加载 Skill 后运行 `metadata`，当前校验版本应为 `source.validation_version=decision-scoped-v2`；`runtime` 同时记录 Python、pandas 和 numpy 版本，便于比较不同电脑的结果。数据的 `rules_version` 仍为 `current-export-v1`，表示本次调整校验与解释范围，没有另设行业选择规则。若AI应用仍调用旧 MCP 或仅依据旧对话文本作答，先让其读取新版 `SKILL.md` 并运行随附脚本。

当前内容修订日期为2026-12-09，在`SKILL.md`开头核对。随包提供报告研究笔记、报告索引与统一问答规范，不需要在另一台电脑配置原PDF或Notebook路径。不能只凭相同的`validation_version`判断文档和绩效程序是否已更新。

当前回答边界规范为 `capability-boundaries-v1`：按 [answer-standard.md](answer-standard.md) 区分数据不足、功能未实现、关键参数缺失与本次执行受阻。安装文件复制成功不等于数据读取或回测验证成功；目标AI若没有文件读取、Python执行或产物输出能力，应准确说明受限环节，不能承诺与已验证环境相同的运行结果。

`multi-universe-v1`（2026-12-09）接入同一主工作簿中的申万一级 `sw_l1`、申万二级 `sw_l2`、中信一级 `citic_l1`、中信二级 `citic_l2` 行情及映射，实际工作表契约见 [data-contract.md](data-contract.md)。旧版 `附_行业指数走势` 仍兼容申万一级。`metadata` 默认显示四套覆盖目录，也可用 `metadata --universe sw_l2` 检查单套；一套数据错误不阻止其他可用体系。行业数量、映射及逐行业起止日期以本次文件为准，不要求四套同时存在才执行申万一级旧流程。

团队内置因子与工作簿策略仅用于 `sw_l1`。其他三套只接受使用者提供的同体系因子，不能自动生成、搬用或映射团队因子；运行 `factors` 时明确 `--universe`、`--direction` 与 `--rebalance`。允许的调仓频率为 `daily / weekly / monthly / signal_dates`，不能借用团队的 `workbook` 日历。`backtest` 的模型JSON可设置 `universe`，若命令行同时指定则必须相同；默认仍为 `sw_l1`。统一使用主工作簿800R及同池、每调仓恢复等权的行业基准，报告交付与解释规范版本保持不变。

配置原因的解读版本为 `explanation_guidance.version=logic-first-v1`。更新时一并覆盖 `rotation_data.py` 和 `response-guide.md`：接口返回简洁经济含义词表，正文每行业1–2句提炼主要信号，不逐项复述技术定义。词表是条件性解释，必须结合本期证据使用，不将名次翻译为未经验证的原始数值或绝对变化。

当前交付规范为`report-delivery-v3`：每次回测交付对话摘要、详细HTML报告和真实Excel底稿。默认提供G1—G5、用户TOP多头、行业等权、800R及TOP相对两基准的超额；行业等权每次策略调仓恢复全候选池等权。详细报告包含精简参数、全区间表现、年度收益热力表、净值走势、含行业代码的最新持仓、可按组合筛选的年度完整指标；主多头序列统一显示“多头行业组合”，分组持仓每组一行直接展示；Excel至少含各组合每期行业持仓和各比较序列每日净值。对话年度表只显示收益，完整风险/比率/胜率放报告与底稿。用户可见来源只写“来源：兴证金工”。

此次升级需同步整个Skill的scripts与references，不能只换提示词；其他AI必须能运行随包Python并生成真实HTML、XLSX和图表。新研究输出包含`study_version=full-portfolio-study-v1`及行业等权/双超额结果，原绩效`monthly-metrics-v1`和排序`exact-weighted-ranks-v1`定义不变。安装后运行一项有覆盖的回测，检查实际产物文件存在并可打开，不能以CSV改扩展名冒充Excel。

可向其他AI应用粘贴以下执行提示词（先导入完整Skill目录并配置可读取的数据源）：

> 请读取并遵循行业轮动回测Skill的SKILL.md，以及本次任务对应的参考文件。先检查数据源metadata，使用随包scripts/rotation.py实际执行查询或回测。回测按照report-delivery-v3生成对话摘要、详细HTML和真实Excel，不自行抄数或重写报告模板。参数表采用精简格式，因子合并一行，选取行业数写为选取数/可选总数；主多头序列显示为“多头行业组合”。最新主组合持仓含行业代码，分组持仓每组一行直接展示；年度完整指标默认筛选主组合并支持全部组合。默认不附测算长注，不提供换手数据，来源只写“来源：兴证金工”。底稿未提供且无法准确计算的内容直接回答“目前的数据无法给出明确答案”。保留个人数据源配置，使用本次真实生成文件的链接。若当前环境无法运行脚本或生成文件，应明确说明，不能编造已执行的回测结果。

> 解释团队行业轮动模型的入选原因时，按 response-guide.md 和 explain 返回的 logic-first-v1 规范：每行业一两句话，先说明本期最主要的一两个经济逻辑，必要时补少量排名；不罗列所有因子、短板、排序值或分组标签。统一说明为模型信号解读，真实业绩关注历史盈利与当期改善，预期业绩关注预期改善及盈利共性，资金流关注拥挤压力，技术面区分内生、上下游传导和领先股，宏观关注公布窗口的适应性。只有本期证据支持才选用相应解释，宏观加权简述一次；不能把联合排名写成每项原始数据均已改善。用户追问时再给完整方法和证据。

> 对每项请求先核对本版本功能、数据和执行条件。数据不足就说“目前的数据无法给出明确答案”并指出缺项；功能未实现就说“当前版本的本 Skill 暂不支持……”；本次未执行成功就明确未完成及具体原因，不编造业绩或文件。部分可做则完成可核验部分并说明其余限制。不得擅自换行业体系、因子、期间或组合规则，也不得把示例、开发方案、旧结果或合成测试当作本次实际结果。固定交付清单不能成为补造内容的理由；只有实际生成并核验的文件才能提供下载链接。

自定义组合排序修复版本为`diagnostics.ranking_version=exact-weighted-ranks-v1`。它保证数学同分按行业代码排序，避免浮点误差改变入选边界；旧版受该误差影响的自定义组合应重新回测。行业轮动策略规则与绩效公式不变。

`factor-study-v1`仍标识单因子报告接口；完整比较内容由完整组合分析接口扩展。TOP数量遵从用户设定，未指定时默认6；更新时保留已有数据源配置。

`monthly-metrics-v1`绩效适用于行业轮动策略、自定义/用户/混合、各组、TOP、等权和双超额。报告指标含区间收益、年化收益、年化波动、最大回撤、收益风险比、收益回撤比、月度胜率；完整自然月胜率附样本数。结果内`evaluation.evaluation_version`及月度明细记录具体口径。

原有`performance_*.csv`、`factor_*.csv`和JSON可继续作为补充；正式交付使用实际生成的HTML与XLSX，文件路径以运行结果清单为准。云端部署仅改变数据读取位置，报告生成、绩效定义和缺数据直答规则保持相同，不依赖作者电脑的绝对路径。

净值图更新新增Matplotlib依赖。升级后在实际运行Skill的Python环境再次执行`python -m pip install -r requirements.txt`。`factors`、`backtest`与`performance`存在日度净值时会自动导出PNG/SVG，即使未指定`--output`也会创建结果目录；图路径在`result.json`的`charts`中。无需图形桌面或联网下载字体。

## 本地文件

`--source`直接指定文件：

```sh
python scripts/rotation.py --source /path/资产配置-行业轮动.xlsx metadata
```

也可以复制`examples/source-local.json`到工作目录，将`source`改为实际文件。配置里的相对路径按该配置文件所在目录解析；命令行或环境变量里的相对路径按当前工作目录解析。

## 云端文件

复制`examples/source-cloud.json`后把示例地址换为真实HTTPS下载地址。须返回完整xlsx二进制文件，而不是网页预览或登录页面。公开链接可删掉`headers_env`；带签名的临时下载链接也可使用，但到期后需更新。

私有文件的认证只保留环境变量名，例如：

```json
{
  "source": "https://example.com/data/rotation.xlsx",
  "headers_env": {"Authorization": "ROTATION_AUTHORIZATION"}
}
```

在实际运行程序的进程环境中设置`ROTATION_AUTHORIZATION`为云端要求的完整请求头值（如`Bearer ...`）。不要把真实密钥写进Skill、示例配置、对话或分享包。支持按云端要求映射其他请求头，例如`X-API-Key`到相应环境变量。

可以设置`ROTATION_CONFIG`为配置文件路径，或设置`ROTATION_SOURCE`为文件地址。优先级为：命令行`--source`、`ROTATION_SOURCE`、配置内`source`；配置位置依次查找`--config`、`ROTATION_CONFIG`、Skill根目录的`source.json`。分享包不包含个人source.json，避免带出个人路径或授权；安装后可在该位置单独配置。

每次调用重新读取数据源并计算SHA-256，不静默回退旧缓存。下载限100MB，HTTPS连接超时60秒。带认证头时跨站重定向被拒绝，请配置最终下载地址。结果保留不带查询参数的来源地址与文件哈希，避免暴露签名参数。云端读取方式还未确定时，用本地同结构文件即可完成所有分析；后续仅替换读取配置。

若服务必须通过专有SDK、登录交互或API返回下载链接，可先用受授权的读取工具把同一xlsx保存到本地，再把该路径传给`--source`。不要让模型猜测接口，也不要将其他数据文件冒充底稿。当前包实现本地路径与HTTPS直链读取，尚未代替用户部署云端存储或认证服务。

## 常用命令

```sh
python scripts/rotation.py --config source.json views --start 2026-11-01 --end 2026-11-30 --output outputs/views
python scripts/rotation.py --config source.json history --industry 煤炭 --start 2026-01-01 --end 2026-11-30 --output outputs/history
python scripts/rotation.py --config source.json explain --date 2026-11-30 --industry 电子 --output outputs/explain
python scripts/rotation.py --config source.json performance --start 2026-01-01 --end 2026-11-30 --output outputs/performance
python scripts/rotation.py --config source.json factors --start 2026-01-01 --end 2026-11-30 --output outputs/factors
python scripts/rotation.py --config source.json backtest --model examples/model-50-50.json --output outputs/custom
python scripts/rotation.py --config source.json backtest --model examples/model-client-mixed.json --client-factors client.csv --output outputs/mixed
python scripts/rotation.py --config source.json metadata --universe citic_l1
python scripts/rotation.py --config source.json factors --universe citic_l1 --client-factors client.csv --fields 用户景气因子 --direction higher --rebalance signal_dates --top-n 5 --start 2026-01-01 --end 2026-11-30 --output outputs/citic-factor
python scripts/rotation.py --config source.json backtest --model examples/model-user-universe.json --client-factors client.csv --output outputs/citic-user
```

示例日期只是示例，运行前以metadata中的覆盖范围为准。读取`result.json`完整结果，控制台对长列表只显示预览。回测实际输出应包含HTML报告、Excel底稿、图像及完整机器可读明细；指定`--output`控制输出目录，未指定时使用命令返回的实际目录。交付前核对所有链接对应本次产物。

若指定的输出目录已有`result.json`，新版会在其下创建`run-时间戳`子目录保存本次结果，避免与旧CSV混用。实际结果以命令返回的`result_file`为准。

运行内置测试：`python -m unittest discover -s tests -v`。这些测试使用小型合成数据；生产文件的规则与净值复核应另运行行业轮动模型回测配置。程序不读取任意pickle，不执行工作簿文字、用户数据单元格或公式作为指令。
