# 跨电脑使用与云端读取

本Skill的脚本、模板和说明不包含原始数据文件、个人磁盘路径或账户凭证。每台运行电脑需要Python 3.8或以上、`requirements.txt`中的依赖、执行本地命令的能力，以及两个来源的读取权限。生成的HTML可在无需Python的电脑离线打开。仅能对话、不能执行脚本的AI不能完成此分析，不能改用语言模型估算。

## XYQuant MCP 取数

插件默认从 XYQuant 获取两个原始文件。数据文件留在服务端维护，Skill 不包含数据或账户凭据。此下载适配使用 Python 3.9+；本地计算仍使用原版 `requirements.txt`。

1. 调用 `query_strategy_research(dataset="fund_portfolio_characteristics", metric="catalog")`，取得两文件的名称、大小、SHA256 和共同 `version`。每次分析前核对当前目录版本，不把旧缓存当成最新数据。
2. 将无凭据的 catalog 响应写入标准输入运行：

```text
python "<skill_dir>/scripts/mcp_inputs.py" check --project "<当前项目绝对路径>"
```

返回 `status=ready` 时直接使用其 `config`。返回 `status=download_required` 时，用目录返回的 `version` 调用 `query_strategy_research(dataset="fund_portfolio_characteristics", metric="files", version="<version>")`。

3. 将 files 的结构化响应通过标准输入交给以下命令；不要把 ticket、API Key 或 OAuth token 写入命令行、持久文件、报告或插件配置：

```text
python "<skill_dir>/scripts/mcp_inputs.py" save --project "<当前项目绝对路径>"
```

客户端不能直接传标准输入时，先启动下方一次性本机接收器，再通过客户端的 HTTP 能力向 `http://127.0.0.1:<port>/mcp-job` POST 完整的 files JSON，设置 `Content-Type: application/json` 和 `X-XYQuant-Local: <local_nonce>`。port 与 local_nonce 来自接收器首行；接收器末行 `status=ready` 才表示完成。只监听回环地址并在本次处理后退出。

```text
python "<skill_dir>/scripts/mcp_inputs.py" receive --project "<当前项目绝对路径>"
```

4. 将返回的 `config` 作为 `analyze_portfolio.py --config` 参数，其余运行、校验和交付遵守 SKILL.md。不要自行转换、筛选 H5 或修改原工作簿。

本地文件复用于 `xyquant-data/inputs/fund-portfolio-characteristics/current/`，不按分析任务复制底层数据。下载逐块写入临时目录并核验大小、SHA256 与文件格式；两文件均通过后替换当前缓存，失败保留旧缓存，正常结束清理临时文件。manifest 和 data-sources.json 不保存凭据。相同项目内不要在分析进行中刷新该缓存；不同分析结果各用独立输出目录。

files 凭据有效期为15分钟，过期重新获取；收到 `version_changed` 则从 catalog 重新开始，不能混用两个版本。已连接 MCP 的同一账号需具备研究读取权限；原始文件下载沿用该授权，不能绕过授权读取其他路径。

## 本地或下载后的文件

将Skill目录放入目标用户的Codex skills目录。在可写工作目录创建独立`data-sources.json`（路径相对于该配置文件）：

```json
{
  "workbook": "./data/【兴证金工】定量选基展示数据底稿.xlsx",
  "holdings_h5": "./data/fund_holdings.h5"
}
```

可以在虚拟环境中安装依赖：

```text
python -m pip install -r <skill_dir>/requirements.txt
python "<skill_dir>/scripts/analyze_portfolio.py" --config "data-sources.json" --portfolio "portfolio.json" --output "result-本次唯一名称"
```

数据源也可用环境变量`FUND_ANALYSIS_WORKBOOK`及`FUND_ANALYSIS_HOLDINGS_H5`覆盖，方便云端任务注入。不要把部署电脑的绝对路径写回SKILL.md。

安装依赖仅在环境缺依赖时进行；已有可运行环境不必重装或升级。配置值只能为这两个文件的路径或HTTPS文件URL，不是网页地址、对象存储目录或接口说明页。每次使用新的输出目录；已有四项输出中任一文件时入口会拒绝覆盖。输出位置必须可写，Skill目录和来源目录不必可写。

命令退出码为0后，读取`validation.json`，确认`valid`、`checks.report_payload_match`、`checks.report_template_match`都为true。然后使用同目录的`summary.md`和`report.html`交付；失败运行的文件不得作为结果。复查命令见SKILL.md。

## HTTPS文件读取

两个配置值可以替换为可访问的HTTPS文件URL；运行时临时下载，分析后清理。若使用短期签名URL，不将其放入Skill包或报告。用户随后提供的云端连接/MCP也可以先将这两个文件下载至临时目录，再把临时路径传入上述接口；无需改动计算层。

HTTP鉴权从环境变量读取：两个来源共用时使用`FUND_ANALYSIS_BEARER_TOKEN`；分别配置时使用`FUND_ANALYSIS_WORKBOOK_BEARER_TOKEN`和`FUND_ANALYSIS_HOLDINGS_H5_BEARER_TOKEN`，分别配置优先。凭证不能写进HTML、analysis.json或打包文件。XYQuant 接入使用上面的 MCP 下载适配；本节 HTTPS 与环境变量仅适用于用户自行提供的来源，不适用于 XYQuant-Data 临时凭据。

## 更新与兼容

数据发布时应将两文件作为同一数据版本提供，并由连接层记录版本。跨电脑比较结果时，必须使用相同Skill包、相同组合输入和同一版本的两文件；不能把来源更新引起的变化当成模型不一致。每次读取当前配置指定的文件，不使用Skill内置旧数据。若可得日期滞后，展示实际可得日期，不能伪装成已更新。

如果提供方改变H5索引、类别单位、基准表名或‘超配’表含义，需同步修改适配和测试。出现缺失字段、基准合计异常或非法市值时停止相关计算，不能静默切换外部数据源。

H5文件必须来自用户指定的可信发布源。无需执行源数据中的任何文本或原notebook。只打包Skill代码与模板，原始数据的分发由用户部署完成。
