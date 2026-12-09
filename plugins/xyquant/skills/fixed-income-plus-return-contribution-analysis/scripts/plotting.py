"""本地Pillow绘图；按结构化结果绘制，空值明确断线。"""
from collections import defaultdict
from PIL import Image,ImageDraw,ImageFont
from query import half_periods
def plot(rows,out,kind):
 def font(size):
  for family in ('Arial.ttf','DejaVuSans.ttf'):
   try:return ImageFont.truetype(family,size)
   except OSError:pass
  return ImageFont.load_default(size=size)
 series=[];records=[]
 if kind=='trend':
  groups=defaultdict(dict)
  for r in rows:groups[(r['code'],r['metric'])][r['period']]=r
  if len(groups)>8:raise ValueError('趋势图最多8条序列，请减少基金或指标')
  lo=min(r['period'] for r in rows);hi=max(r['period'] for r in rows);labels=half_periods(lo,hi)
  for (code,m),by in groups.items():
   vals=[by[p]['value'] if p in by and by[p]['status']=='available' else None for p in labels]
   series.append((code+' / '+m,vals));records.extend({'code':code,'period':p,'metric':m,'value':v} for p,v in zip(labels,vals))
 else:
  if len(rows)>16:raise ValueError('横向比较最多16个观测，请减少基金或指标')
  short={'equity_investment_contribution':'Equity','dividend_contribution':'Dividend','equity_capital_gain_contribution':'Equity gain','bond_investment_contribution':'Bond','coupon_contribution':'Coupon','bond_capital_gain_contribution':'Bond gain'}
  labels=[r['code']+'\n'+short.get(r['metric'],r['metric']) for r in rows]
  vals=[r['value'] if r['status']=='available' else None for r in rows];series=[('Contribution',vals)];records=[{k:r[k] for k in ('code','period','metric')}|{'value':v} for r,v in zip(rows,vals)]
 values=[v*100 for _,vs in series for v in vs if v is not None]
 if not values:raise ValueError('没有可画的有效数值')
 low=min(0,min(values));high=max(0,max(values));span=high-low or 1;low-=span*.08;high+=span*.08
 im=Image.new('RGB',(1400,900),'white');d=ImageDraw.Draw(im);left,right,top,bottom=110,1350,85,660;colors=['#234F78','#B46028','#42816B','#825DA3','#A34155','#59798B','#84702C','#3A7174']
 d.text((left,20),'Half-year return contribution / average fund size',fill='#24364A',font=font(26))
 periods=sorted({r['period'] for r in rows});subtitle=periods[0] if len(periods)==1 else periods[0]+' to '+periods[-1]
 d.text((left,55),subtitle+' | source: query JSON',fill='#64717E',font=font(16));d.text((16,top-30),'%',fill='#24364A',font=font(18))
 y=lambda v:bottom-(v-low)/(high-low)*(bottom-top)
 x=lambda i:left+(right-left)*(i/(len(labels)-1) if kind=='trend' and len(labels)>1 else (i+.5)/len(labels))
 for i in range(6):
  val=low+(high-low)*i/5;yy=y(val);d.line((left,yy,right,yy),fill='#E0E5EA',width=1);d.text((12,yy-9),f'{val:.2f}',fill='#566575',font=font(16))
 d.line((left,y(0),right,y(0)),fill='#7A8793',width=2)
 for j,(label,vs) in enumerate(series):
  previous=None
  for i,v in enumerate(vs):
   xx=x(i)
   if v is None:
    previous=None
    if kind=='bar':d.text((xx-14,y(0)-20),'n.a.',fill='#777777',font=font(14))
    continue
   yy=y(v*100)
   if kind=='trend':
    if previous:d.line((*previous,xx,yy),fill=colors[j%len(colors)],width=3)
    d.ellipse((xx-4,yy-4,xx+4,yy+4),fill=colors[j%len(colors)]);previous=(xx,yy)
   else:
    width=min(58,(right-left)/len(vs)*.65);d.rectangle((xx-width/2,min(yy,y(0)),xx+width/2,max(yy,y(0))),fill=colors[i%len(colors)]);d.text((xx-26,yy-23 if v>=0 else yy+5),f'{v*100:.2f}%',fill='#24364A',font=font(14))
  if kind=='trend':d.text((left+(j%2)*610,760+(j//2)*28),label,fill=colors[j%len(colors)],font=font(15))
 for i,label in enumerate(labels):d.multiline_text((x(i),bottom+15),label,anchor='ma',align='center',fill='#24364A',font=font(14))
 d.text((left,875),'Source: query result JSON. Missing observations break lines. Values are not fund total returns.',fill='#64717E',font=font(14));im.save(out)
 return records
