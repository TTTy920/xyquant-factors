"""Original V1 text cleaning, unchanged semantics."""
import re
PURE={'','0','00','fetching','fetching...','null','none','nan','undefined','n/a','na','--','-','#null!','#n/a','#value!','#ref!','#div/0!','#name?','#num!','#spill!','#calc!'}
ERROR=re.compile(r'Fetching(?:\.{3}|…)|#(?:NULL!|N/A\b|VALUE!|REF!|DIV/0!|NAME\?|NUM!|SPILL!|CALC!)',re.I)
STANDALONE=re.compile(r'(?<![A-Za-z0-9_])(?:Fetching|NULL|undefined|NaN)(?![A-Za-z0-9_])',re.I)
def clean(v):
    if v is None:return '', '缺失_空白', ''
    t=str(v)
    if not t.strip():return '', '缺失_空白', ''
    if isinstance(v,(int,float)) and not isinstance(v,bool) and v==0:return '', '缺失_零占位', t
    if t.strip().lower() in PURE:return '', ('缺失_零占位' if t.strip() in {'0','00'} else '缺失_占位符'), t.strip()
    removed=[]
    def drop(m):removed.append(m.group());return ''
    c=STANDALONE.sub(drop,ERROR.sub(drop,t))
    if '_x000D_' in c:
        removed.append('_x000D_→换行');c=c.replace('_x000D_\n','\n').replace('_x000D_','\n')
    if not c.strip():return '', '缺失_清除后为空', '|'.join(removed)
    return c,('有效_已清理异常' if removed else '有效_原文保留'),'|'.join(removed)
