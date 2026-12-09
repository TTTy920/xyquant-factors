from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd


START = pd.Timestamp("2014-12-31")
WINDOWS = (1, 3, 5, 10, 20, 40, 60, 120)
SMA_WINDOW = 20
DIRECTIONS = {"upDown": "融资升、成交额降", "downUp": "融资降、成交额升"}
INDUSTRIES = dict(zip(
    "801010 801030 801040 801050 801080 801110 801120 801130 801140 801150 "
    "801160 801170 801180 801200 801210 801230 801710 801720 801730 801740 "
    "801750 801760 801770 801780 801790 801880 801890 801950 801960 801970 801980".split(),
    "农林牧渔 基础化工 钢铁 有色金属 电子 家用电器 食品饮料 纺织服饰 轻工制造 医药生物 "
    "公用事业 交通运输 房地产 商贸零售 社会服务 综合 建筑材料 建筑装饰 电力设备 国防军工 "
    "计算机 传媒 通信 银行 非银金融 汽车 机械设备 煤炭 石油石化 环保 美容护理".split(),
    strict=True,
))
INDUSTRY_ORDER = (
    "传媒 电力设备 电子 房地产 纺织服饰 非银金融 钢铁 公用事业 国防军工 环保 机械设备 基础化工 "
    "计算机 家用电器 建筑材料 建筑装饰 交通运输 煤炭 美容护理 农林牧渔 汽车 轻工制造 商贸零售 "
    "社会服务 石油石化 食品饮料 通信 医药生物 银行 有色金属 综合"
).split()
BOND_CODES = ["H00985", "CBA00101"]
EQUITY_CORE = ["000300", "932000", "399371", "399370", "000985"]
EQUITY_CODES = [*EQUITY_CORE, *INDUSTRIES]
ASSETS = dict(zip(
    [*BOND_CODES, *EQUITY_CORE],
    ["中证全指全收益", "中债新综合财富（总值）", "沪深300", "中证2000", "国证价值", "国证成长", "中证全指"],
    strict=True,
)) | INDUSTRIES
SIGNAL_FIELDS = ["financing", "turnover"]


@dataclass(frozen=True)
class Sources:
    cutoff: pd.Timestamp
    opens: pd.DataFrame
    closes: pd.DataFrame
    bonds: pd.DataFrame
    signals: pd.DataFrame
    coverage: dict


def read_csv(directory, name, fields, codes=None):
    path = directory / name
    keys = ["date", "code"] if codes is not None else ["date"]
    columns = [*keys, *fields]
    frame = pd.read_csv(path, usecols=columns, dtype="string", encoding="utf-8-sig", keep_default_na=False)
    if frame.empty:
        raise ValueError(f"{name} 没有数据")
    if codes is not None:
        frame = frame.loc[frame.code.isin(codes)].copy()
        missing = set(codes) - set(frame.code)
        if missing:
            raise ValueError(f"{name} 缺少指数代码 {', '.join(sorted(missing))}")
    dates = pd.to_datetime(frame.date, format="%Y-%m-%d", errors="coerce")
    if dates.isna().any() or not frame.date.str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
        raise ValueError(f"{name} 日期必须为 YYYY-MM-DD")
    frame["date"] = dates
    if frame.duplicated(keys).any():
        duplicate = frame.loc[frame.duplicated(keys), keys].iloc[0].to_dict()
        raise ValueError(f"{name} 含重复行情键 {duplicate}")
    for field in fields:
        clean = frame[field].str.strip()
        numeric = pd.to_numeric(clean.where(clean != ""), errors="coerce").astype(float)
        invalid = clean.ne("") & (~np.isfinite(numeric) | numeric.le(0))
        if invalid.any():
            raise ValueError(f"{name} 的 {field} 包含非空但非正有限数值")
        frame[field] = numeric
    return frame.sort_values(keys)


def _last_valid_dates(complete):
    return {
        str(label): complete.index[complete[label]].max().strftime("%Y-%m-%d") if complete[label].any() else None
        for label in complete.columns
    }


def load_sources(directory: Path, requested_cutoff: str | None) -> Sources:
    signals = read_csv(directory, "signals.csv", SIGNAL_FIELDS).set_index("date")
    base = read_csv(directory, "equity.csv", ["open", "close"], [code for code in EQUITY_CORE if code != "932000"])
    scale = read_csv(directory, "equity_csi2000.csv", ["open", "close"], ["932000"])
    industry = read_csv(directory, "equity_industry.csv", ["open", "close"], INDUSTRIES)
    bond = read_csv(directory, "bonds.csv", ["close"], BOND_CODES)
    stocks = pd.concat([base, scale, industry], ignore_index=True)
    if stocks.duplicated(["date", "code"]).any():
        raise ValueError("股票行情文件之间存在重复的日期与指数代码")
    opens = stocks.pivot(index="date", columns="code", values="open")
    closes = stocks.pivot(index="date", columns="code", values="close")
    # 国证成长的有收盘行情日期界定与现有面板一致的 A 股交易日历。
    calendar = closes["399370"].dropna().index
    if (calendar.dayofweek >= 5).any():
        raise ValueError("国证成长日历包含周末，须检查交易日与行情日期")
    opens = opens.reindex(calendar)[EQUITY_CODES]
    closes = closes.reindex(calendar)[EQUITY_CODES]
    bonds = bond.pivot(index="date", columns="code", values="close").reindex(calendar)[BOND_CODES]
    signals = signals.reindex(calendar)

    equity_available = opens.notna() & closes.notna()
    critical = pd.concat([signals.notna(), equity_available[EQUITY_CORE], bonds.notna()], axis=1)
    complete = critical.all(axis=1)
    if not complete.any():
        raise ValueError("两条信号和所需股票、债券基准没有共同完整的交易日")
    if requested_cutoff is None:
        cutoff = calendar[complete][-1]
    else:
        cutoff = pd.Timestamp(requested_cutoff)
        if cutoff not in calendar:
            raise ValueError(f"{requested_cutoff} 不在输入的 A 股交易日历内")
        if not complete.loc[cutoff]:
            missing = critical.columns[~critical.loc[cutoff]].tolist()
            raise ValueError(f"{requested_cutoff} 基准或信号数据不全，缺少 {', '.join(missing)}")
    if cutoff < START:
        raise ValueError("数据截止日必须在回测开始日之后")
    if len(signals.loc[calendar < START].dropna()) < SMA_WINDOW + 1:
        raise ValueError("输入缺少 2014-12-31 之前的历史与均线预热数据，请保留全量历史")

    part = equity_available.loc[cutoff, list(INDUSTRIES)]
    missing_industry = [INDUSTRIES[code] for code in part.index[~part]]
    coverage = {
        "latest_calendar_date": calendar[-1].strftime("%Y-%m-%d"),
        "latest_complete_inputs": _last_valid_dates(critical),
        "industry_count_at_cutoff": int(part.sum()),
        "industries_missing_at_cutoff": missing_industry,
    }
    return Sources(cutoff, opens.loc[:cutoff], closes.loc[:cutoff], bonds.loc[:cutoff], signals.loc[:cutoff], coverage)
