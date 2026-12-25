import pandas as pd
import numpy as np
LABELS={'sched_dist': '预约提前天数', 'roe_q': '单季ROE', 'roe_yoy': 'ROE同比变化', 'np_yoy': '单季归母同比', 'q_np_share': '单季归母占TTM'}

def winsor_z(x: pd.Series) -> pd.Series:
    x = pd.to_numeric(x, errors="coerce")
    q = x.quantile([0.01, 0.99])
    if pd.notna(q.iloc[0]) and pd.notna(q.iloc[1]):
        x = x.clip(float(q.iloc[0]), float(q.iloc[1]))
    sd = float(x.std(ddof=0))
    if not np.isfinite(sd) or sd <= 0:
        return pd.Series(np.nan, index=x.index, dtype=float)
    return (x - x.mean()) / sd

def neutralize_joint(sub: pd.DataFrame, col: str, min_n: int = 20) -> pd.Series:
    z = winsor_z(sub[col])
    mv = pd.to_numeric(sub["log_mv"], errors="coerce")
    out = pd.Series(np.nan, index=sub.index, dtype=float)
    good = z.notna() & mv.notna()
    if int(good.sum()) < min_n:
        return out
    ind = sub.loc[good, "industry_name"].fillna("未知").astype(str)
    dummies = pd.get_dummies(ind, drop_first=True, dtype=float)
    X = np.column_stack([np.ones(int(good.sum())), dummies.to_numpy(float), mv[good].to_numpy(float)])
    beta, *_ = np.linalg.lstsq(X, z[good].to_numpy(float), rcond=None)
    res = z[good].to_numpy(float) - X @ beta
    sd = float(np.std(res, ddof=0))
    if sd > 0:
        res = res / sd
    out.loc[good] = res
    return out

def add_wz_resid(df: pd.DataFrame, y: str, xs: list[str], out_col: str, min_n: int = 100) -> pd.Series:
    res = pd.Series(np.nan, index=df.index, dtype=float)
    d = df.dropna(subset=[y] + xs)
    for _, g in d.groupby("date", sort=True):
        if len(g) < min_n:
            continue
        yy = winsor_z(g[y])
        X = np.column_stack([np.ones(len(g))] + [winsor_z(g[c]).to_numpy(float) for c in xs])
        ok = np.isfinite(yy) & np.isfinite(X).all(axis=1)
        if int(ok.sum()) < min_n:
            continue
        beta, *_ = np.linalg.lstsq(X[ok], yy[ok].to_numpy(float), rcond=None)
        res.loc[g.index[ok]] = yy[ok].to_numpy(float) - X[ok] @ beta
    return res

def pct(x):
    return (x.rank(method="average")-1)*100/(x.count()-1) if x.count()>1 else x*float("nan")
def score(d,day,controls=None):
    d=d.copy()
    d["date"]=day
    if controls is None: controls=["car","prior"] if day.month in (8,10) else []
    z={}
    for col in LABELS:
        if controls:
            d["adjusted"]=add_wz_resid(d,col,controls,"adjusted")
            raw="adjusted"
        else: raw=col
        x=neutralize_joint(d,raw)
        d[col+"_分"]=pct(x)
        z[col]=winsor_z(x)
    z=pd.DataFrame(z)
    d["有效维度"]=z.count(axis=1)
    d["综合分"]=pct(z.fillna(0).mean(axis=1).where(d["有效维度"]>0))
    return d
