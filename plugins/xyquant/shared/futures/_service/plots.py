import os
from pathlib import Path
import numpy as np
import pandas as pd
FIN={"IH","IF","IC","IM","T","TL","TS","TF"}
def draw(corr,net,symbol,contract,dates,k,low,high,path,crowding=None,extra_note=''):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib import font_manager as fm
    font=os.environ.get('FUTURES_CJK_FONT')
    for candidate in [font,'/System/Library/Fonts/STHeiti Light.ttc','/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc']:
        if candidate and Path(candidate).exists():fm.fontManager.addfont(candidate);plt.rcParams['font.family']=fm.FontProperties(fname=candidate).get_name();break
    plt.rcParams['axes.unicode_minus']=False
    n=len(corr);fig,ax=plt.subplots(figsize=(max(11,n*.5+4),max(10,n*.5+3)))
    values=np.ma.masked_invalid(corr.values);im=ax.imshow(values,cmap='RdBu_r',vmin=-1,vmax=1)
    labels=list(corr.columns)
    ax.set_xticks(range(n));ax.set_yticks(range(n));ax.set_xticklabels(labels,rotation=90,fontsize=9);ax.set_yticklabels(labels,fontsize=9)
    for i in range(n):
        for j in range(n):
            v=corr.iloc[i,j]
            if pd.notna(v):ax.text(j,i,f'{v:.2f}',ha='center',va='center',fontsize=7 if n>20 else 8,color='white' if abs(v)>.65 else '#202020')
    fig.colorbar(im,ax=ax,fraction=.035,pad=.025,label='相关系数')
    names={'IH':'上证50','IF':'沪深300','IC':'中证500','IM':'中证1000','T':'10年期国债','TL':'30年期国债','AG':'白银','CU':'沪铜','FU':'燃油','M':'豆粕','MA':'甲醇','RB':'螺纹钢','TA':'PTA','V':'PVC'}
    title=f'{extra_note or names.get(symbol,symbol)} {symbol}'+(f' / {contract}' if contract else (' / 全合约已公布排名' if symbol in FIN else ' / 主力+次主力'))+f' 会员持仓热力图\n{dates[0]:%Y-%m-%d} 至 {dates[-1]:%Y-%m-%d}，{len(dates)}个交易日'
    ax.set_title(title,fontsize=15,pad=15)
    fig.tight_layout();fig.savefig(path,dpi=135,bbox_inches='tight');plt.close(fig)
