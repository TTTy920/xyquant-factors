"""Shared constants; no network dependencies."""
import hashlib,json,os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
TAXONOMY=json.loads((ROOT/'references/taxonomy.json').read_text(encoding='utf-8'))
OBJECTS=TAXONOMY['objects']
RULE_VERSION='0.3.1'
QUERY_VERSION='0.3.1'
RULE_FILES=['taxonomy.json','research-methodology.md','viewpoint-taxonomy.md','extraction-rules.md','output-schema.json','edge-cases.md','topical-research.md','topic-output-schema.json']
def rules_hash():
    h=hashlib.sha256()
    for name in RULE_FILES:
        p=ROOT/'references'/name
        h.update(name.encode());h.update(p.read_bytes())
    return h.hexdigest()
def digest(value):
    text=value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()
def dumps(value): return json.dumps(value,ensure_ascii=False,indent=2)
def default_db():
    p=os.environ.get('FUND_VIEW_DB')
    if not p: raise ValueError('请用 --db 或 FUND_VIEW_DB 指定Skill目录外的数据库')
    return p
def add_db_argument(parser):
    value=os.environ.get('FUND_VIEW_DB')
    parser.add_argument('--db',default=value,required=not bool(value))
def canonical(value):
    if value in OBJECTS:return value
    if value in TAXONOMY.get('ambiguous_queries',{}): raise ValueError(f'对象“{value}”含义不唯一，请明确宏观消费或消费板块')
    found=[k for k,v in OBJECTS.items() if value==v['name'] or value in v['aliases']]
    if len(found)!=1: raise ValueError(f'对象未唯一匹配：{value}。开放主题请使用标准对象＋detail字段')
    return found[0]

NATURES=['历史市场回顾','当前基本面判断','未来基本面展望','市场走势判断','投资价值判断','投资操作与计划','未明确性质']
DIRECTIONS=['乐观','中性','悲观','未提及']
STATUSES=['明确观点','仅提及','混合观点','未提及','无数据','待分析','部分分析','分析失败']
HORIZONS=['短期','中期','长期','中长期','未明确']
JUDGMENTS=set(NATURES)-{'历史市场回顾','投资操作与计划','未明确性质'}
