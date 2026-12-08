# 基金季报观点分析 V0.3.2

面向FOF等基金研究的本地Skill。保留基金及季度经理研究、专题观点提取、筛选、历史和比较；本版优化HTML呈现，研究规则、数据接口和缓存识别沿用V0.3.1，无需因换样式重新分析。

## XYQuant 直接取数

使用插件连接的 `query_fund_quarterly_reports` 按需获取原文，按[取数说明](references/xyquant-data.md)接收至本地原版SQLite后执行研究。无需下载全量Excel，分析规则与报告实现保留。

## 导入与使用

在WorkBuddy导入完整Skill目录或精简ZIP，保留SKILL.md、agents、examples、references、scripts的相对位置。旧版另存回退，避免混装。上传团队授权的新版Excel（A:F基础、后续两组对应季度的经理名单及文本，季度数量自动识别），由Agent用prepare_data.py建立安装目录外的本地SQLite；已有兼容数据库可继续使用，原Excel不修改。

直接自然语言提问，例如“某经理最近两个报告期对经济是什么观点？”“比较几只基金对科技的看法”。简单问题简明答复，复杂专题/跨期/多产品研究默认生成HTML。对话仅给核心结论、主要变化、必要口径和已生成文件入口；不重复报告全文或技术日志。用户指定Markdown、Excel、CSV时按指定形式输出。

## HTML四模块

- **观点总览**：查询主体/对象/时间标题，基金数、报告记录数、独立期文本数和覆盖率，实际观点结论及真正的跨期矩阵，产品分歧与必要分布。
- **原文检索**：报告期、基金、基金类型、对象、方向、状态六项筛选；先看判断、依据和关键证据，完整相关原文可展开、复制并查看每个产品来源。仅原文、标签及依据等内容严格一致才合并。
- **跨期变化**：优先重要变化，按方向、措辞、新增消失、关联范围及产品共识/分歧阅读；完整事件可展开。
- **观点明细**：保留全部判断及无方向状态，支持筛选、排序、证据追溯和完整结构化记录查看。

筛选只作用于检索及明细，总览与跨期保持完整研究范围；不偷偷更换统计分母。原文不加省略号、不模糊去重。报告为单文件、自包含，可用系统浏览器离线打开；不用启动网站服务，不依赖网络、CDN或特定平台组件。打印包含四模块及完整原文，并恢复原筛选状态。

## 生成与旧报告换样式

```bash
python scripts/research_outputs.py --input result.json --format html --out report_v032.html
python scripts/research_outputs.py --input result.json --format brief --artifact report_v032.html --out brief.md
# 已有旧HTML内含唯一research-data结构结果时，可直接换样式：
python scripts/research_outputs.py --input report_v031.html --format html --out report_v032.html
# 保留的其他格式：
python scripts/research_outputs.py --input result.json --format markdown --out report.md
python scripts/research_outputs.py --input result.json --format csv --out papers
node scripts/export_results.mjs result.json papers.xlsx
```

没有research-data的手写HTML不能从正文猜测恢复标签，应使用原已保存的RESULT.json或查询已有结构化结果。换样式和导出复用同一份数据，不重新语义分析；简报入口只指向实际存在且内容对应的HTML。

## 环境和研究边界

Python 3.10+；HTML、Markdown、CSV及查询使用标准库，Excel导入需openpyxl。Excel底稿可选Node.js及已授权@oai/artifact-tool，可设FUND_PYTHON为解释器路径；缺环境时使用CSV，不自动下载依赖。打开HTML报告只需本地浏览器。

呈现版本0.3.2，研究文档Schema、查询与研究规则仍0.3.1，缓存规则哈希不变。基金产品/管理团队公开材料不归为经理个人独立表达，经理只按对应季度名单关联；未提及、仅提及、混合、待分析、无数据和失败严格区分。真实语义处理遵循团队对当前Agent和公司数据的授权，不配置外部模型API。MCP仅保留原接口契约，Word自动生成仍未提供。
