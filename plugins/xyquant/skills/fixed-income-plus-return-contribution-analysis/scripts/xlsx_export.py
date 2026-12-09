"""标准openpyxl导出，无Node依赖。字符串按原文写入，不执行公式。"""
from io import BytesIO
import json,zipfile,math
from xml.etree import ElementTree as ET
from openpyxl import Workbook
from openpyxl.styles import Font,PatternFill,Alignment
from openpyxl.utils import get_column_letter

LABELS={'code':'基金代码','name':'基金简称','category':'基金分类','inception':'成立日期','period':'报告期末','metric_label':'指标名称','metric':'标准指标','raw_field':'原始指标','value':'原始比例','display_percent':'贡献展示','status':'数据状态','raw_type':'原始类型','raw_state':'原始状态','raw_value':'原始值','sheet':'原始工作表','cell':'单元格','number_format':'原展示格式','raw_xml':'XML原值','version':'来源版本','position':'展示顺序','competition_rank':'实际排名','tie_count':'并列数量','sort_metric':'排序指标','sort_value':'排序原始比例','valid_n':'有效期数','mean':'半年度平均贡献','sample_std':'贡献样本标准差','positive_count':'正贡献期数','negative_count':'负贡献期数','zero_count':'原始零值期数','is_true_zero':'原始数值为零','rounded_display_zero':'两位百分比格式显示为零','positive_ratio':'正贡献期数占比','max_positive_streak':'最长连续正贡献期数','trailing_positive_streak':'末尾连续正贡献期数','min':'最小贡献','max':'最大贡献','delta_percentage_points':'贡献变化（百分点）','prior_period':'比较期末','manager_names':'经理名单','manager_period':'经理快照日期','manager_status':'经理数据状态','manager_sheet':'经理原始工作表','manager_cell':'经理单元格','manager_raw_type':'经理原始类型','manager_raw_value':'经理原始值','manager_version':'经理来源版本'}
TEXT={'code','period','prior_period','manager_period','raw_xml','version','manager_version','cell','manager_cell'}
NUMBERS={'value','sort_value','mean','sample_std','min','max','delta_percentage_points'}
def literal(cell,value):
 cell.value=value
 if isinstance(value,str):cell.data_type='s'
def xlsx_bytes(result,matrix):
 wb=Workbook();wb.properties.creator='LKY';wb.properties.lastModifiedBy='LKY';s=wb.active;s.title='查询底稿';s.sheet_view.showGridLines=False
 headers=matrix[0]
 for i,h in enumerate(headers,1):literal(s.cell(1,i),LABELS.get(h,h))
 for r,row in enumerate(matrix[1:],2):
  for c,value in enumerate(row,1):
   x=s.cell(r,c);literal(x,value);key=headers[c-1]
   if key in TEXT:x.number_format='@'
   if key in NUMBERS:x.number_format='0.00000000000000000'
   if key=='positive_ratio':x.number_format='0.00%'
   x.font=Font(name='微软雅黑',size=10,color='253A4B');x.alignment=Alignment(vertical='center',wrap_text=key in ('manager_names','manager_raw_value','raw_xml'))
  s.row_dimensions[r].height=32
 for c,key in enumerate(headers,1):
  width=18
  if key in NUMBERS:width=29
  if key in ('name','category','raw_field','metric_label'):width=25
  if key in ('metric','sort_metric'):width=45
  if key in ('manager_names','manager_raw_value','raw_value'):width=34
  if key in ('version','manager_version','raw_xml'):width=52
  s.column_dimensions[get_column_letter(c)].width=width
 for x in s[1]:x.fill=PatternFill('solid',fgColor='304F68');x.font=Font(name='微软雅黑',size=10,bold=True,color='FFFFFF');x.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
 s.row_dimensions[1].height=32;s.freeze_panes='C2';s.auto_filter.ref=s.dimensions
 if len(matrix)==1:s.cell(2,1,'本次查询无符合条件记录；不是数据错误或数值0。')
 q=wb.create_sheet('查询口径');q.sheet_view.showGridLines=False
 info=[('项目','内容'),('来源版本',result['data_version']),('查询结果引用',result['result_ref']),('原始文件',result.get('source_file')),('原型版本',result.get('prototype_version')),('研究口径','原始比例保持不变，百分比仅展示；贡献差值为百分点；经理为报告期末快照；不作跨期加总或个人能力评价。')]
 for k,v in result.get('request',{}).items():
  if k=='filters':info.extend((f'筛选条件{i+1}',json.dumps(x,ensure_ascii=False)) for i,x in enumerate(v))
  else:info.append((k,v if isinstance(v,str) else json.dumps(v,ensure_ascii=False)))
 for r,(key,value) in enumerate(info,1):
  literal(q.cell(r,1),key);literal(q.cell(r,2),value)
  for x in q[r]:x.font=Font(name='微软雅黑',size=10,color='253A4B');x.alignment=Alignment(vertical='top',wrap_text=True)
  q.row_dimensions[r].height=48 if value is not None and len(str(value))>90 else 30
 for x in q[1]:x.fill=PatternFill('solid',fgColor='304F68');x.font=Font(name='微软雅黑',size=10,bold=True,color='FFFFFF')
 q.column_dimensions['A'].width=24;q.column_dimensions['B'].width=104;q.freeze_panes='A2'
 buf=BytesIO();wb.save(buf)
 # openpyxl默认数值串行化可能只保留16位有效数字。将原始Python实数的
 # round-trip表示写回标准OpenXML数值v节点，保留原始double，不做收益计算。
 ns='http://schemas.openxmlformats.org/spreadsheetml/2006/main';ET.register_namespace('',ns)
 output=BytesIO()
 with zipfile.ZipFile(buf) as source,zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as target:
  for item in source.infolist():
   content=source.read(item.filename)
   if item.filename=='xl/worksheets/sheet1.xml':
    root=ET.fromstring(content);cells={x.attrib['r']:x for x in root.iter('{'+ns+'}c')}
    for row_idx,row in enumerate(matrix[1:],2):
     for col_idx,v in enumerate(row,1):
      if type(v) not in (int,float):continue
      if not math.isfinite(v):raise ValueError('不能导出非有限数值为有效Excel数值')
      cell=cells[f'{get_column_letter(col_idx)}{row_idx}'];node=cell.find('{'+ns+'}v')
      if node is None:node=ET.SubElement(cell,'{'+ns+'}v')
      node.text=repr(v);cell.attrib['t']='n'
    content=ET.tostring(root,encoding='utf-8',xml_declaration=True)
   target.writestr(item,content)
 return output.getvalue()
