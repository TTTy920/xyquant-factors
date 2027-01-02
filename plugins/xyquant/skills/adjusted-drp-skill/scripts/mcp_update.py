"""用 XYQuant query_market_observation 的已发布序列增量更新，只在内存中拼接。"""
import numpy as np
import pandas as pd
from market_v2 import NAME

EQUITY = "万得全A"


def recent_pages(query, start, end):
    """服务端可注入同步查询函数，返回 MCP structuredContent 字典。"""
    dates = dict(start=start, end=end, limit=50)
    dataset = "equity_bond_valuation"
    score = query(dataset=dataset, metric="percentiles", **dates)
    equity = query(dataset=dataset, metric="underlying", version=score["version"], **dates)
    bond = query(dataset="financing_turnover_divergence", metric="bonds", codes=["CBA00101"], **dates)
    return dict(percentiles=score, underlying=equity, bonds=bond)


def frame(pages, metric, date):
    p = pages[metric]
    dataset = "financing_turnover_divergence" if metric == "bonds" else "equity_bond_valuation"
    if p.get("status") != "ok" or p.get("dataset") != dataset or p.get("metric") != metric:
        raise ValueError(f"MCP 返回数据集不匹配 {metric}")
    if p.get("next_offset") is not None or not p.get("version"):
        raise ValueError(f"{metric} 需要完整同版本数据，请补齐分页或刷新源工作簿")
    data = pd.DataFrame(p["rows"], columns=p["columns"])
    if metric == "bonds":
        data = data.loc[data["code"].isin(["CBA00101", "CBA00101.CS"])]
    data.index = pd.to_datetime(data.pop(date), errors="raise")
    if data.empty or not data.index.is_unique or data.index.hasnans:
        raise ValueError(f"{metric} 无数据或日期不唯一")
    return data.sort_index()


def extend(sig, bond, pages, end=None):
    # Wind 点位可延伸至信号截止日以后，并可能含上一日占位。只信任原表的共同历史。
    bond = bond.loc[:sig.index[-1]]
    if bond.empty:
        raise ValueError("原表在信号区间内没有债券指数点位")
    q = frame(pages, "percentiles", "日期")["股债性价比2.0"]
    x = frame(pages, "underlying", "日期")[EQUITY]
    y = frame(pages, "bonds", "date")["close"]
    if pages["percentiles"]["version"] != pages["underlying"]["version"] or not x.index.equals(q.index):
        raise ValueError("MCP 分位数和万得全 A 的版本或日期不同")
    if pages["percentiles"].get("unit") != "%":
        raise ValueError("MCP 分位数的单位应为百分数")
    q = (q.astype(float) / 100).round(12)
    x, y = x.astype(float), y.astype(float)
    if end:
        q,x,y=(s.loc[:pd.Timestamp(end)] for s in (q,x,y))
    if not q.between(0,1).all() or not all((np.isfinite(s) & (s > 0)).all() for s in (x,y)):
        raise ValueError("MCP 数据缺失或数值异常，不做前填")
    for old,new,label in [(sig[NAME],q,NAME),(sig[EQUITY],x,EQUITY),(bond,y,"CBA00101")]:
        common = old.index.intersection(new.index)
        if common.empty or min(old.index[-1],new.index[-1]) != common[-1]:
            raise ValueError(f"{label} 与原表缺少衔接日，请补足重叠交易日")
        if not np.allclose(old.loc[common],new.loc[common],rtol=0,atol=1e-9):
            raise ValueError(f"{label} 重叠数据有修订，请先更新完整工作簿")
        print(f"MCP {label} 重叠 {len(common)} 日核对通过")
    # 仅追加新记录，不覆盖共同历史，不延用节假日点位。
    extra = pd.DataFrame({NAME:q,EQUITY:x}).loc[lambda df:df.index>sig.index[-1]]
    sig = pd.concat([sig[[NAME,EQUITY]], extra])
    bond = pd.concat([bond, y.loc[y.index>bond.index[-1]]]).rename("CBA00101.CS")
    print(f"MCP 追加发布信号 {len(extra)} 日，最新 {sig.index[-1].date()}，分位数 {sig[NAME].iloc[-1]:.2%}，中债截至 {bond.index[-1].date()}")
    return sig, bond
