---
name: factor-download
description: 通过 XYQuant MCP 查询通用因子和策略研究资料，预览因子并沿用MCP授权下载到本地项目。
---

# 因子与策略资料

使用当前客户端已授权的 XYQuant MCP 连接。首次连接、授权过期或登录失败时，通过当前客户端的原生 MCP OAuth 入口完成授权，再继续原查询。

- Codex 按插件提示连接。已配置名为 `xyquant` 的服务时，也可执行 `codex mcp login xyquant`。
- Claude Code 在 `/mcp` 中选择 `xyquant` 并按提示授权。
- WorkBuddy 在连接器管理中连接或重新连接 `xyquant`。
- OpenCode 在 `/mcps` 中连接 `xyquant`。

密码和 OAuth 凭据由网站与客户端处理。权限、数据覆盖和研究资料以实际返回为准。

## 查询

- 通用因子库使用 `query_factor_catalog`。省略参数可查看目录和总数，用 `search` 搜索，用 `factor` 读取单个因子的定义、覆盖和授权日期。`preview_factor` 预览指定因子、日期和股票，最多 50 行。全市场统计使用完整导出。日期用 YYYY-MM-DD，股票用含交易所后缀的代码，例如 000001.SZ。
- 策略介绍、表现及净值使用 `query_strategy_research`，默认 `dataset="strategies"`。先搜索目录，再使用目录返回的 strategy_id。净值分页时固定 version、按 next_offset 翻页。遇到 version_changed 时从第一页重查。保留原表名称、统计期间及空值。
- 查询研究团队或团队分工使用 `query_strategy_research(dataset="team")`。省略 `search` 查看团队名单，提供关键词可检索姓名或研究方向。该入口只读取展示工作簿资料，不提供策略个股因子值。
- 组合收益归因使用 [portfolio-attribution](../portfolio-attribution/SKILL.md)，通过 `query_stock_data` 获取基础数据和预置持仓，在本地估计因子收益并计算归因。

## 导出与下载

1. 确定因子、首尾日期、所需股票范围和实际项目目录。如果用户要求全市场，使用账号可见的全量范围。为本次请求生成 UUID，以它作为 `request_id` 调用 `create_export`。提交响应丢失时先以同一 `request_id` 调用 `get_export`。确需重试创建时复用原编号与原条件。
2. 保存返回的 `id`。使用 `get_export(job_id=...)` 等待 ready，按建议间隔或每 5 秒查询。请求编号和任务编号二选一。临时网络错误有限退避重试，过期或失败时说明原因。要找回最近的任务，单独调用 `get_export(recent=true)`，最多返回当前账号的 20 条记录。
3. 用户要保存到项目时，在文件就绪后调用 `get_export(job_id=..., include_download=true)`，取得含五分钟内有效的单文件下载凭据的任务对象。该步骤沿用当前 MCP 授权，无需再次网页登录。向 [本地下载脚本](scripts/download.py) 的标准输入传入该 JSON 对象，作为数据安全序列化，不将返回值拼入可执行代码。用宿主提供的不回显输入或进程 stdin，不把凭据写入文件、日志、聊天回复或命令行参数。使用当前宿主可用的 Python 3.9+ 解释器，Windows 可用 `py -3`。

   ```text
   python3 "<Skill目录>/scripts/download.py" save --project "<当前项目的绝对路径>"
   python3 "<Skill目录>/scripts/download.py" status --project "<当前项目的绝对路径>" --job "<任务编号>"
   ```
4. 保持本地任务运行直至结束。脚本将文件保存到 `downloads/factors/<任务编号>/`，按字节数和 SHA-256 核验。只在返回 ready 时报告实际绝对路径、大小和校验值。临时网络故障会有限重试。中断或凭据到期时，用同一任务重新取下载凭据后再运行；已有的相同文件会复用。
5. 如果当前客户端仍显示旧参数列表，先刷新 MCP 连接或更新插件；不要因缺少 `include_download` 就要求用户网页登录。MCP 返回授权失效时按客户端提示重新连接；缺少 `factors:download` 时说明需补充该连接的下载权限。用户主动选择网页或运行环境无法执行本地脚本时，可打开[个人空间的因子下载](https://47.103.215.251/factors/preview/#factor-download)页面，在「最近导出」中下载已有任务；网页有独立的登录会话。
