---
name: earnings-score-offline
description: 离线查询沪深股票五维盈利评分、比较同行和重仓股、解释上季归母增速及事前超额引起的排名翻转，按单季利润、累计利润或同比增速做情景测算。适用于没有数据库连接的财报分析。
---

# 离线盈利评分

从当前项目目录调用 Python 3.10+ 和本 Skill 的 requirements.txt 所列依赖。示例中的 scripts/ 请换成本 Skill 的脚本目录绝对路径，工作目录保持为当前项目。评分只读项目中的本地快照。依赖缺失时提示安装 python -m pip install -r requirements.txt。缓存只有一个评分日，不能推断其他日期的真实排名。

## 取得同一版本的快照

1. 每次分析前调用 `query_strategy_research(dataset="earnings_score", metric="catalog")`，将结构化结果通过标准输入交给 `python scripts/mcp_inputs.py check --project .`。返回 ready 时直接使用已核验的缓存。
2. 返回 download_required 时，使用上一步的 version 调用 `query_strategy_research(dataset="earnings_score", metric="files", version="<version>")`。将结构化结果通过标准输入交给 `python scripts/mcp_inputs.py save --project .`。若客户端需要本机中转，可改用 `python scripts/mcp_inputs.py receive --project .`，按接收器首行给出的 port 和 local_nonce 向 `http://127.0.0.1:<port>/mcp-job` POST 完整的 files JSON，使用 `Content-Type: application/json` 和 `X-XYQuant-Local: <local_nonce>`。以脚本最终返回 ready 为准。
3. 文件保存在项目的 `xyquant-data/inputs/earnings-score/current/`。版本变化时从 catalog 重试。用户明确要求离线时可直接使用已有的完整快照，注明实际日期。未授权或未取得完整快照时说明原因，不将旧数据当成最新数据。
4. 仅向 MCP 请求版本和下载凭据，持仓、股票和模拟参数均留在本地。凭据不写入命令行、文件或报告。取数过程与评分输出分开。

## 查询与比较

    python scripts/score.py 农业银行 工商银行
    python scripts/score.py 600369.SH 601990.SH
    python scripts/score.py --holdings holdings.csv --out scores.csv

股票可用六位代码、带交易所后缀代码或准确简称。持仓清单为 UTF-8 CSV，code 列逐行列出股票。逐股检查未匹配记录。导出为原截面明细，保留各持仓行，不按持仓权重汇总。只传解析后的参数。

先说明缓存筛选日、行情日、最新入样公告、样本数。逐股给出名称、代码、盈利报告期、公告日、来源、有效项数、综合分、五项原值与分数。注明估算、报告期差异及缺失，nan 和 NaT 表示缺失。最近入样公告不代表上游已同步至该日。综合分是全市场百分位，不能解释为上涨概率。

比较时按同一列看两家公司谁领先，依次对照基础、仅上季、仅事前、双控分。只有8月和10月采用双控，其余月份实际综合分等于基础分，其他口径仅供模拟解释。事前超额为季末对应交易日至披露前交易日相对中证500的对数收益差，上季同比取正式单季归母，限±300%。缺少控制变量时双控可能缺失。行业内筛选沿用全市场分数。

## 单股情景

    python scripts/score.py 300502 --yoy 80 100 120
    python scripts/score.py 300502 --profit 30 40
    python scripts/score.py 300502 --period 2026-12-31 --cumulative 140 160

每次一只股票，各情景分别替换。--yoy 为单季归母同比百分数，--profit 为单季归母亿元，--cumulative 为年初至报告期末累计归母亿元。默认改写该股票当前报告期，指定季末可模拟紧接一季，最晚到缓存日所属季度。遇到新公告先核对报告期、单季或累计、币种和单位。区间预告可分别输入上下限和中点。上年亏损用绝对基数，零基数不用增速反推。

可用 --roe 指定单季ROE百分数，默认用最近可得权益估算。--car 输入事前对数超额百分数，未指定时同季沿用已有公告的事前超额，新增已结束季度采用截至共同行情日的估计值。模拟沿用缓存日评分规则、预约因子、行业市值、其他公司原值，重跑全市场回归及排名。若新公告跨期或改期，应明确这些限制。模拟不写回缓存，--out 只导出原始查询结果。

## 口径

同一报告期优先正式财报、快报、预告。五项为预约提前自然日、单季ROE、ROE同比变化、单季归母同比、单季归母占滚动四季利润。占比要求本期与去年同期四季利润和均为正。8月和10月先做双变量回归，随后所有月份均做行业与总市值对数联合中性化。分项按有效样本排名，综合分按五项残差分别缩尾标准化后等权合成再排名，缺项按标准分零处理，全缺不评分。勿直接平均五项百分位。

factor_snapshot.parquet 保存全市场因子与分数，quarterly_financials.parquet 保存每股最多12期有效盈利记录，current_period.parquet 保存有效预约、盈利及情景超额，metadata.json 标示日期与单位。未包含历史全版本、未来收益或数据源账户。数据使用和转发范围按持有人的授权执行。
