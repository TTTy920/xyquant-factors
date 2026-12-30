---
name: cn-asset-esg-practice-policy-design
description: 为公募基金开展ESG同业比较及公司可持续投资制度编写。用于按非货币公募规模比较公开政策、全部年份投票与反对弃权排名、两类ESG产品及策略原文、独董联合提名实践，管理月度数据快照，并拆解协会要求、逐章选择同业、保留内部待填、生成带依据Word。直接使用当前对话AI进行机构查询、PDF审阅和制度编写，预留海外策略数据；不默认制作产品材料或独立尽责管理制度。
---

# 国内资管机构ESG实践查询及基金公司ESG制度自定义设计

先遵循[对话入口与展示规则](references/conversation-and-display.md)：按独立平台用户处理，不带入历史客户身份；需要时展示功能导航和示例。独董提名用表格，秩鼎数据对外标“来源：秩鼎”并注明时点，不默认暴露Excel名及快照ID。协会制度要求解读以用户指定清单为主表；四份重点章节比较为同行研究基础，逐字证据仍核对原PDF。

运行 `python scripts/guide_tool.py requirements` 获取《可持续投资管理制度清单1113.docx》完整内容；governance、evaluation、strategy-risk-climate、conflicts-review-disclosure分别读取四份指定比较文档。`menu`显示导航与展示规则。全部来源保存在references/user-approved-guides.json，按需取用。

## XYQuant 数据接入

先按[研究包下载说明](references/mcp-data.md)调用已授权的 `query_esg_data`，获取目录并准备当前版本。MCP 仅提供研究资料。客户 PDF、事实、草稿及生成结果留在本地。下文的 `assets/*.json` 和 `references/*.json` 都相对于下载器返回的研究包目录，Markdown、Python 及依赖清单仍在 Skill 中。

## 执行顺序

0. 涉及机构对比、产品或实践数据时，先读[机构数据与更新](references/market-data-and-updates.md)，查询公司及同业的制度来源、产品策略、投票和独董提名情况。使用数据来源实际时点；这些实践是研究参考，不是ESG质量评分或是否适用协会要求的自动法律结论。

1. 阅读[输入与适用范围](references/intake-and-scope.md)，识别新建或修订，集中确认客户信息。未知内部信息留位。只处理公司制度；将产品层面要求另列衔接提示。
2. 加载`references/regulatory-baseline.json`。核对本次适用版本和实际业务类型；必要时依据用户允许的来源更新官方原文。区分强制、采用某方法后强制、鼓励、公司自拟及产品要求。不要将公司制度覆盖全资产理解成所有产品必须同样操作。
3. 阅读[选择与写作](references/writing-and-selection.md)。运行`python scripts/policy_tool.py catalog`，按章展示同业选项和写法差异，允许每章不同机构或多家组合。先用境内公募，其他机构须说明类别。不得把未披露推断成不存在。
4. 复制`assets/client-intake.json`为本次客户输入，填写已确认事实、`peer_choices`和模块。运行下方prepare产生可修改的draft.json。所附基础条文全部是自拟，不是已经按选择改写的成品。
5. 用peers命令获取所选机构的历史研究归纳和原章节候选，回看全文。逐条改写draft.json中的paragraphs，填写实际采用的peer_fact_ids、basis_kind、adaptation_note；只在证据支持时引用同业。客户公开资料引用须保存标题、URL、访问日及原文定位，在company_source_ids登记。自拟内容明确标注，不复制上一客户特征。
6. 将监督和培训写入组织章，将制度修订和评价标准年度适用性评估写入附则。第三方数据写履职措施，不直接把协会不免责句当公司正文。保持必要而简洁，不扩建未要求的复杂流程。
7. 运行audit并逐项核查，修复明显缺口；未知业务适用、待填内部规则和产品衔接事项列入交付说明。覆盖矩阵引用不能证明正文已落实，不把程序检查当合规认证。
8. 按[交付验收](references/output-and-acceptance.md)生成Word、读取输出并渲染检查。带未知项的稿件标讨论稿。修订既有文档需保留原批注并按用户范围调整；结构化脚本无法无损保存源文档批注时，改用文档工具局部编辑，不冒称已保留。

9. 参考产品合同写法时，通过market_store.product_rows或market_store读取真实原文，在条款`product_strategy_refs`填写code、snapshot_id、manager及可选原文摘录excerpt；正文原创改写，adaptation_note说明采用何思路及适用原因。产品合同不等同于该公司的公司制度；后续境外产品标签不可自动转成中基协类别。

## 本地命令

在当前项目根目录调用本技能的脚本绝对路径，以下 scripts/ 均指本技能的 scripts/。Python 3.10+；生成Word需要python-docx，Excel导入需要openpyxl，PDF提取需要pypdf。优先使用运行平台自带依赖；不要自动安装服务或要求API密钥。

```text
python scripts/policy_tool.py catalog
python scripts/policy_tool.py requirements --mode active_main
python scripts/policy_tool.py peers --chapter evaluation --institution 华安基金 --passages
python scripts/policy_tool.py prepare --profile /path/client.json --out /path/draft.json
python scripts/policy_tool.py audit --draft /path/draft.json --out /path/audit.json
python scripts/policy_tool.py generate --draft /path/draft.json --out-dir /path/result
```

generate不调用模型、不自动完成同业改写；由执行本技能的AI在第五步完成。此分工保证可核对引用，避免把固定模板冒称定制结果。draft.json中的client和clauses均可编辑；不要往技能目录写客户输出。

## 参考库

| 资源 | 作用 |
| --- | --- |
| `references/regulatory-baseline.json` | 已核验的十五条协会原文及分拆要求；含版本和适用条件 |
| `references/peer-practices.json` | 既有机构对比研究；保留未披露、未单列等限制 |
| `references/peer-source-passages.json` | 十七份来源的原章节和PDF物理页文本，用于回看证据 |
| `references/huaan-topics.json` | 华安议题参考及不能等同交易所原始清单的说明 |
| `assets/client-intake.json` | 客户事实、分章选择、内部待填字段和模块开关 |
| `assets/policy-clauses.json` | 原创基础条文，需结合客户和已核验同业改写 |

需要搜索时优先运行peers，不把全部来源一次装入上下文；在源文件中按机构、原章节标题和关键词定向检索。验证具体事实时阅读完整相关段落，而非只看关键词。

## 对话入口与本地执行

直接在当前对话中查询机构、比较同行、询问章节、上传PDF审阅或设计制度，复用宿主的 XYQuant 连接，无需另接模型。首次查询按研究包版本解压 SQLite。显式指定 FUND_ESG_DB 或 FUND_ESG_DATA_DIR 时使用指定的本地库，保留已有月度更新。客户材料保存于work/esg-policy-workspaces，不混入同行库。

机构查询运行 scripts/market_store.py manager 机构名；比较及排名运行 overview --sort nonmoney_aum；产品运行 products --manager 机构名。调用时使用技能脚本绝对路径。

PDF审阅使用scripts/policy_workspace.py命令：--session case01 ingest 文件.pdf；read DOCUMENT_ID --start 1；prepare-review DOCUMENT_ID --mode active_main；save-review REVIEW_ID findings.json。由当前AI逐页审阅，输出全部19项findings，含requirement_id、status、explanation、evidence（page、quote）、suggestion。状态为已覆盖、部分覆盖、未覆盖、不适用或材料不足以判断。findings.json包含findings数组、industry_observations数组及summary。已覆盖须原文证据，未通读或扫描提取空白不能断言未覆盖。同行比较须真实peer_fact_ids。脚本核验引用并生成Word，不能取代实质判断。

投票默认是用户确认的原附件全部记录合计，源表含跨年会议，不得将合计冒称纯2025年度。按年度提问须依据实际会议年份筛选并单列缺失。当前政策及数据均属已收录样本，未收录不代表不存在；不把产品名称或合同关键词类别直接等同监管合规分类。
