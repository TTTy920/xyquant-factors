"""Excel源适配与规范化；只读，不执行归因模型。"""
import hashlib,json,math,re,zipfile
from collections import Counter
from datetime import datetime,date
from pathlib import Path
from xml.etree import ElementTree as ET
import openpyxl

METRICS={
 'equity_investment_contribution':('股票投资收益拆分','股票投资贡献'),
 'dividend_contribution':('股票投资收益拆分','股息贡献'),
 'equity_capital_gain_contribution':('股票投资收益拆分','资本利得贡献'),
 'bond_investment_contribution':('债券投资收益拆分','债券投资贡献'),
 'coupon_contribution':('债券投资收益拆分','票息贡献'),
 'bond_capital_gain_contribution':('债券投资收益拆分','资本利得贡献')}
ALIASES={**{k:k for k in METRICS},'股票投资贡献':'equity_investment_contribution','股票贡献':'equity_investment_contribution','股票端':'equity_investment_contribution','股息贡献':'dividend_contribution','股息':'dividend_contribution','股票资本利得贡献':'equity_capital_gain_contribution','股票资本利得':'equity_capital_gain_contribution','债券投资贡献':'bond_investment_contribution','债券贡献':'bond_investment_contribution','债券端':'bond_investment_contribution','票息贡献':'coupon_contribution','票息':'coupon_contribution','债券资本利得贡献':'bond_capital_gain_contribution','债券资本利得':'bond_capital_gain_contribution'}
def digest(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
def iso(v):
 if isinstance(v,(datetime,date)):return v.strftime('%Y-%m-%d')
 raise ValueError(f'预期Excel日期，实际为{v!r}')
def raw_value(c):
 return iso(c.value) if isinstance(c.value,(date,datetime)) else c.value
def raw_state(c):
 v=c.value
 if v is None:return 'blank'
 if c.data_type=='e':return 'excel_error'
 if type(v) is bool:return 'boolean_true' if v else 'boolean_false'
 if type(v) in (int,float):
  if not math.isfinite(v):return 'nonfinite'
  return 'numeric_zero' if v==0 else 'numeric'
 if isinstance(v,str) and v.strip() in ('-','—','–'):return 'dash_missing'
 if isinstance(v,str) and v.strip() in ('0','0.0','0.00'):return 'text_zero'
 return 'other_text'
def research_state(raw,period,inception):
 if period<inception:return 'pre_inception'
 if raw in ('numeric','numeric_zero'):return 'available'
 if raw=='boolean_false':return 'unavailable_false'
 if raw=='dash_missing':return 'missing_dash'
 return 'unavailable_'+raw
def names(c):
 v=c.value
 if v is None or type(v) is bool or (type(v) in (int,float) and v==0) or str(v).strip() in ('0','-','—','–',''):return [],[]
 if not isinstance(v,str):return [],['non_text_manager']
 tokens=[x.strip() for x in re.split(r'[,，、;；\n\r]+',v) if x.strip()]
 if any(x=='0' for x in tokens):return [],['mixed_zero_manager']
 duplicates=[k for k,n in Counter(tokens).items() if n>1]
 return list(dict.fromkeys(tokens)),duplicates

class ExcelAdapter:
 def __init__(self,path,require_managers=False):
  self.path=Path(path);self.sha256=digest(path);self.book=openpyxl.load_workbook(path,data_only=False)
  self.funds={};self.columns={};self.manager_columns={};self.layouts={};self.raw={};self.require_managers=require_managers
  ns={'s':'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
  with zipfile.ZipFile(path) as z:
   for i,s in enumerate(self.book,1):
    root=ET.fromstring(z.read(f'xl/worksheets/sheet{i}.xml'))
    self.raw[s.title]={c.attrib['r']:(c.find('s:v',ns).text if c.find('s:v',ns) is not None else '') for c in root.findall('.//s:c',ns)}
  for s in self.book:
   if s.title not in {x[0] for x in METRICS.values()}:raise ValueError('出现未知工作表，请先人工检查结构')
   headers={c.value:c.column for c in s[2] if isinstance(c.value,str)}
   if not all(k in headers for k in ['证券代码','证券简称','投资类型(二级分类)','基金成立日']):raise ValueError('缺少基础字段')
   self.layouts[s.title]={'rows':s.max_row,'columns':s.max_column,'headers':headers,'merged':[str(x) for x in s.merged_cells.ranges]}
   groups={}
   for merged in s.merged_cells.ranges:
    if merged.min_row==1:
     for c in range(merged.min_col,merged.max_col+1):groups[c]=s.cell(1,merged.min_col).value
   fs={};cols={};mgr={}
   for c in s[2]:
    if isinstance(c.value,(datetime,date)):
     period=iso(c.value);group=groups.get(c.column,s.cell(1,c.column).value)
     keys=[k for k,(sheet,label) in METRICS.items() if sheet==s.title and label==group]
     if len(keys)==1:
      if (keys[0],period) in cols:raise ValueError('重复指标日期')
      cols[(keys[0],period)]=c.column
     elif group is None and s.title=='股票投资收益拆分':
      if period in mgr:raise ValueError('重复经理日期')
      mgr[period]=c.column
     else:raise ValueError(f'日期列无法识别：{s.title}!{c.coordinate}')
   for r in range(3,s.max_row+1):
    code=s.cell(r,headers['证券代码']).value
    if code is None:continue
    if not isinstance(code,str) or not re.fullmatch(r'\d{6}\.[A-Z]+',code):raise ValueError('代码必须保留文本与市场后缀')
    if code in fs:raise ValueError('重复基金代码')
    fs[code]={'code':code,'name':s.cell(r,headers['证券简称']).value,'category':s.cell(r,headers['投资类型(二级分类)']).value,'inception':iso(s.cell(r,headers['基金成立日']).value),'row':r}
   self.funds[s.title]=fs;self.columns[s.title]=cols
   if mgr:self.manager_columns[s.title]=mgr
  if set(self.funds)!=set(x[0] for x in METRICS.values()):raise ValueError('需要股票及债券两表')
  stock,bond=[self.funds[x] for x in ['股票投资收益拆分','债券投资收益拆分']]
  if set(stock)!=set(bond):raise ValueError('两表基金集合不一致')
  for code in stock:
   if any(stock[code][k]!=bond[code][k] for k in ['name','category','inception']):raise ValueError('两表基础信息不一致')
  periodsets=[{p for key,p in self.columns[s] if key==m} for m,(s,_) in METRICS.items()]
  if not all(x==periodsets[0] for x in periodsets):raise ValueError('六指标日期不一致')
  self.periods=sorted(periodsets[0]);self.base=stock
  if any(p[5:] not in ('06-30','12-31') for p in self.periods):raise ValueError('仅接受已确认半年度报告期')
  if require_managers and set(self.manager_columns.get('股票投资收益拆分',{}))!=set(self.periods):raise ValueError('经理日期与收益日期不一致')
 def observations(self):
  for metric,(sheet,label) in METRICS.items():
   s=self.book[sheet]
   for code,f in self.funds[sheet].items():
    for p in self.periods:
     c=s.cell(f['row'],self.columns[sheet][(metric,p)]);rs=raw_state(c);state=research_state(rs,p,f['inception']);v=c.value if rs in ('numeric','numeric_zero') else None
     yield {'code':code,'period':p,'metric':metric,'value':v,'raw_json':json.dumps(raw_value(c),ensure_ascii=False,allow_nan=False) if rs!='nonfinite' else json.dumps(str(c.value)),'raw_type':c.data_type,'raw_state':rs,'status':state,'raw_field':label,'sheet':sheet,'cell':c.coordinate,'number_format':c.number_format,'raw_xml':self.raw[sheet].get(c.coordinate,''),'version':self.sha256}
 def managers(self):
  s=self.book['股票投资收益拆分']
  for code,f in self.base.items():
   for p,cidx in self.manager_columns.get(s.title,{}).items():
    c=s.cell(f['row'],cidx);ns,dup=names(c)
    yield {'code':code,'period':p,'names':ns,'duplicates':dup,'raw_json':json.dumps(raw_value(c),ensure_ascii=False),'raw_type':c.data_type,'status':'pre_inception' if p<f['inception'] else ('available' if ns else 'unavailable'),'sheet':s.title,'cell':c.coordinate,'number_format':c.number_format,'version':self.sha256}
