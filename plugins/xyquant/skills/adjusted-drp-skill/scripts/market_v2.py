"""读取市场观察的已保存值，从原始数据复算全A版股债性价比 2.0。"""
from pathlib import Path
import pandas as pd
from mcp_source import DrpTables
from pandas.tseries.holiday import USFederalHolidayCalendar


NAME = "改进股债性价比2.0"



def clean(frame):
    frame = frame.loc[frame.index.notna()].copy()
    frame.index = pd.to_datetime(frame.index, errors="raise")
    if frame.empty or frame.index.hasnans or not frame.index.is_unique or not frame.index.is_monotonic_increasing:
        raise ValueError("请检查原始日期序列是否缺失、重复或乱序")
    return frame.apply(pd.to_numeric, errors="raise")


def calculate(source, end=None):
    # 仅使用“计算”A:B,K和“数据”A:D。所有百分率原值均为百分点单位。
    if isinstance(source, DrpTables):
        a = clean(source.prices[["dividendyield2", "wind A"]])
        raw = clean(source.macro)
    else:
        with pd.ExcelFile(source, engine="openpyxl") as book:
            a = clean(book.parse("计算", header=3, usecols="A,B,K", index_col=0))
            raw = clean(book.parse("数据", header=1, skiprows=[2], usecols="A:D", index_col=0))
    if not all(k in col for k,col in zip(["中债国债到期收益率:10年","美国:国债收益率:10年","中长期"],raw.columns)):
        raise ValueError("数据页 B:D 的字段与原模板不符")
    filled = "前一个观测值" in raw.columns[1]
    raw.columns = ["中债10年", "美债10年", "贷款同比"]
    div = a["dividendyield2"].replace(0, float("nan"))
    y = raw[["中债10年","美债10年"]].replace(0, float("nan"))
    # 经济数据可能延伸到未来，股息率也可能有当日占位。仅取股息率和利率表共同覆盖部分。
    if div.dropna().empty or y.dropna(how="all").empty or y.isna().all().any():
        raise ValueError("未读到有效的股息率或利率，请核对缓存")
    stop = min(div.last_valid_index(), y.dropna(how="all").index.max())
    if end:
        stop = min(stop, pd.Timestamp(end))
    div = div.loc[:stop].ffill()

    # Wind“前一个观测值”已按自然日填值。美国联邦假日且数值未变时，
    # 视为沿用上一报价，先还原为空，再对齐 A 股交易日并填充。
    # 这是基于本样本的近似识别规则，无法完整恢复原始美债缺失标记。
    us = y["美债10年"]
    observed = y.copy()
    if filled:
        holidays = USFederalHolidayCalendar().holidays(y.index.min(), stop)
        carried = y.index.isin(holidays) & us.eq(us.shift())
        observed.loc[carried, "美债10年"] = float("nan")
    print("美债口径", "预填序列，按联邦假日及相邻报价识别" if filled else "原始序列，直接对齐A股交易日后前填")
    rates = observed.reindex(div.index).ffill()
    original = us.reindex(div.index).ffill()
    anchor = (rates["中债10年"] + rates["美债10年"]) / 2

    loan = raw["贷款同比"].dropna()
    monthly = loan.groupby(loan.index.to_period("M")).last()
    monthly.index = monthly.index.to_timestamp("M")
    factor = 1 + (monthly.diff(2) / 10).clip(-1,1)
    factor.index += pd.Timedelta(days=15)
    k = factor.reindex(div.index, method="ffill")
    spread = div*k - anchor
    rank = spread.rolling(1000, min_periods=1000).rank(method="average",pct=True)
    result = pd.DataFrame({NAME:rank, "万得全A":a["wind A"].reindex(div.index), "万得全A股息率(%)":div, "贷款调整乘数":k,
        "调整后股息率(%)":div*k, "中债10年(%)":rates["中债10年"], "美债10年(%)":rates["美债10年"],
        "等权利率(%)":anchor, "股债利差(百分点)":spread, "美债原表值(%)":original,
        "美债填充值有调整":original.ne(rates["美债10年"]).astype(int)}).loc["2010-12-31":]
    if result.empty or result[NAME].isna().any():
        raise ValueError("数据不足，请检查 Wind 是否已刷新并保存完整历史")
    return result.rename_axis("Date")


def verify(result, path, sheet=0):
    reference = (path.reference if isinstance(path, DrpTables) else
                 pd.read_excel(path, sheet_name=sheet, usecols=["Date", NAME], index_col=0))
    expected = clean(reference)[NAME].dropna()
    first = max(expected.index.min(), result.index.min())
    last = min(expected.index.max(), result.index.max())
    left, right = result.loc[first:last, NAME], expected.loc[first:last]
    if not len(left) or not left.index.equals(right.index):
        raise ValueError("共同区间无有效数据或交易日序列不同")
    gap = (left-right).abs()
    source_name = path.name if hasattr(path, "name") else Path(path).name
    print(f"{source_name} {first.date()} 至 {last.date()} 一致 {left.eq(right).sum()}/{len(left)}，最大绝对差 {gap.max():.12g}")
    if gap.ne(0).any():
        print(pd.DataFrame({"计算":left,"对照":right})[gap.ne(0)].head(10))
        raise ValueError("校验未通过，优先核对美债原始交易日和历史修订")
    if len(left) != len(result):
        print("提示：参照结果未覆盖全部信号，只验证了共同区间。")
