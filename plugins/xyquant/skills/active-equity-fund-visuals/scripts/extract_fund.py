"""Read one fund from the portable dataset and emit versioned JSON."""
import argparse
from datetime import date
import json
from pathlib import Path
import sqlite3


def rows(db, statement, *values):
    return [dict(r) for r in db.execute(statement, values)]


def lookup(db, identifier):
    key = identifier.strip().upper()
    if key.isascii() and key.isalnum() and key[:6].isdigit() and len(key) in (6,7):
        key += ".OF"
    match = db.execute("SELECT * FROM fund WHERE fund_code=?", (key,)).fetchone()
    if match is not None:
        return dict(match), None
    match = db.execute("SELECT fund_code FROM fund_alias WHERE alias_code=?", (key,)).fetchone()
    if match is not None:
        fund = db.execute("SELECT * FROM fund WHERE fund_code=?", (match[0],)).fetchone()
        return dict(fund), key
    matches = rows(db,"SELECT * FROM fund WHERE fund_name=? ORDER BY fund_code",identifier.strip())
    if not matches:
        matches = rows(db,"""SELECT f.* FROM fund f WHERE f.fund_code IN
            (SELECT fund_code FROM fund_alias WHERE alias_name=? UNION
             SELECT fund_code FROM classification WHERE fund_name=?) ORDER BY f.fund_code""",
                       identifier.strip(),identifier.strip())
    if len(matches) == 1:
        return matches[0], None
    if matches:
        raise ValueError("基金简称对应多个代码：" + "、".join(r["fund_code"] for r in matches))
    raise ValueError(f"分类样本中未找到 {identifier}，请使用基金代码或完整基金简称")


def clipped_year(db, result, code, start, end):
    year = result["year"]
    first = max(start, result["start_date"])
    last = min(end, result["end_date"])
    if (first,last)==(result["start_date"],result["end_date"]):
        return result
    group = result["peer_group"]
    # Benchmark dates coincide with the mainland NAV calendar after its inception.
    # Historical dates without benchmark use the source NAV calendar.
    cal = "market_calendar"
    base = db.execute(f"SELECT max(date) FROM {cal} WHERE date < ?",(first,)).fetchone()[0]
    close = db.execute(f"SELECT max(date) FROM {cal} WHERE date <= ?",(last,)).fetchone()[0]
    candidates = rows(db,"SELECT fund_code FROM annual WHERE year=? AND peer_group=?",(year),group) if group else []
    cohort = {r["fund_code"] for r in candidates} | {code}
    valid = {}
    result.update(start_date=first,end_date=last,nav_start_date=None,nav_end_date=None,fund_return=None,
                  is_partial=1,peer_rank=None,peer_count=None,peer_median=None,outrank_rate=None)
    if not close or close < first:
        return result
    for peer in cohort:
        a = db.execute("SELECT date,nav FROM daily_nav WHERE fund_code=? AND date BETWEEN ? AND ? ORDER BY date LIMIT 1",
                       (peer,base or first,last)).fetchone()
        z = db.execute("SELECT date,nav FROM daily_nav WHERE fund_code=? AND date BETWEEN ? AND ? ORDER BY date DESC LIMIT 1",
                       (peer,first,last)).fetchone()
        if a is None or z is None:
            continue
        ret = z["nav"]/a["nav"]-1 if z["date"] > a["date"] else None
        full = a["date"] == base and z["date"] == close
        if full and ret is not None:
            valid[peer] = ret
        if peer == code:
            result.update(nav_start_date=a["date"],nav_end_date=z["date"],fund_return=ret,is_partial=int(not full))
    if code in valid and group:
        import statistics
        rv = valid[code]
        result.update(peer_rank=1+sum(x>rv for x in valid.values()),peer_count=len(valid),
                      peer_median=statistics.median(valid.values()), outrank_rate=sum(x<rv for x in valid.values())/len(valid))
    return result


SCENARIOS = {
    "市场": ("market",), "市值风格": ("size",),
    "成长价值风格": ("growth_value",), "强势板块": ("sector_first","sector_second"),
}
SECTORS = ("金融地产","周期","先进制造","科技","消费","医药")


def summarize_scenarios(monthly):
    groups = {}
    for item in monthly:
        for dimension, keys in SCENARIOS.items():
            for name in dict.fromkeys(item.get(k) for k in keys):
                if name and item.get("excess_return") is not None:
                    groups.setdefault((dimension,name),[]).append(item["excess_return"])
    return [{"dimension":dim,"scenario":name,"months":len(vals),"mean_excess":sum(vals)/len(vals),
             "win_rate":sum(x>0 for x in vals)/len(vals),"small_sample":len(vals)<6}
            for (dim,name),vals in groups.items()]


def summarize_sector_ability(monthly):
    if not monthly:
        return []
    by_year = {}
    for item in monthly:
        excess = item["excess_return"]
        if excess is None:
            continue
        year = int(item["month"][:4])
        for sector in dict.fromkeys((item["sector_first"],item["sector_second"])):
            if sector in SECTORS:
                by_year.setdefault((sector,year),[]).append(excess)
    first,last = int(monthly[0]["month"][:4]),int(monthly[-1]["month"][:4])
    result = []
    for sector in SECTORS:
        for year in range(first,last+1):
            sample = by_year.get((sector,year),[])
            result.append({"sector":sector,"year":year,"months":len(sample),
                           "mean_excess":sum(sample)/len(sample) if sample else None})
    return result


def extract(dataset, identifier, start=None, end=None):
    from contextlib import closing
    with closing(sqlite3.connect(dataset.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory = sqlite3.Row
        fund, alias = lookup(db,identifier)
        meta = {k:json.loads(v) for k,v in db.execute("SELECT key,value FROM metadata")}
        raw_start = date.fromisoformat(start).isoformat() if start else meta["start_date"]
        raw_end = date.fromisoformat(end).isoformat() if end else meta["performance_end"]
        if raw_start > raw_end:
            raise ValueError("起始日须早于或等于结束日")
        lo = max(raw_start,meta["start_date"],fund["inception_date"] or meta["start_date"])
        hi = min(raw_end,meta["performance_end"])
        disclosures_end = min(hi,meta["holding_end"])
        code = fund["fund_code"]
        y1,y2 = int(lo[:4]),int(hi[:4])
        if lo <= hi:
            annual = rows(db,"SELECT * FROM annual WHERE fund_code=? AND year BETWEEN ? AND ? ORDER BY year",code,y1,y2)
            if start or end:
                annual = [clipped_year(db,r,code,lo if start else r["start_date"],hi if end else r["end_date"]) for r in annual]
            for item in annual:
                base, close = item["nav_start_date"],item["nav_end_date"]
                prices = dict(db.execute("SELECT date,close FROM benchmark_daily WHERE date IN (?,?)",(base,close)))
                item["benchmark_return"] = (
                    prices[close]/prices[base]-1 if item["fund_return"] is not None and base in prices and close in prices
                    else None
                )
            monthly = rows(db,"""SELECT m.*,s.market,s.size,s.growth_value,s.sector_first,s.sector_second,s.style_source
                FROM monthly m JOIN scenario_month s USING(month) WHERE m.fund_code=?
                AND m.month||'-01'>=? AND m.nav_end_date<=? ORDER BY m.month""",code,lo,hi)
            daily = rows(db,"""SELECT n.date,n.nav,b.close benchmark_close FROM daily_nav n
                LEFT JOIN benchmark_daily b USING(date) WHERE n.fund_code=? AND n.date BETWEEN ? AND ? ORDER BY n.date""",code,lo,hi)
        else:
            annual,monthly,daily = [],[],[]
        allocation = rows(db,"SELECT * FROM industry_allocation WHERE fund_code=? AND report_date BETWEEN ? AND ? ORDER BY report_date,industry",
                          code,lo,disclosures_end)
        rotation = rows(db,"""SELECT r.*,w.window_start,w.window_end,w.base_trade_date,w.end_trade_date,w.ranked_industries
            FROM rotation r LEFT JOIN (SELECT DISTINCT report_date,window_start,window_end,base_trade_date,
                end_trade_date,ranked_industries FROM industry_window) w USING(report_date)
            WHERE r.fund_code=? AND r.report_date BETWEEN ? AND ? ORDER BY r.report_date""",code,lo,disclosures_end)
        for item in rotation:
            item["score_window_complete"] = bool(item["window_end"] and item["window_end"] <= hi)
            if not item["score_window_complete"]:
                for name in ("stock_score","buy_score","sell_score","stock_score_coverage",
                             "buy_score_coverage","sell_score_coverage"):
                    item[name] = None
        commentary = rows(db,"""SELECT * FROM commentary WHERE fund_code=? AND report_date BETWEEN ? AND ?
            ORDER BY report_date,CASE report_type WHEN 'Q1' THEN 1 WHEN 'Q2' THEN 2 WHEN 'Q3' THEN 3 WHEN 'Q4' THEN 4 ELSE 5 END""",
                          code,lo,disclosures_end)
        holding = rows(db,"""SELECT * FROM latest_holding WHERE fund_code=?
              AND report_date BETWEEN ? AND ? ORDER BY holding_rank""",code,lo,disclosures_end)
        for item in holding:
            item["concepts"] = rows(db,"""SELECT concept_code,concept_name,snapshot_date FROM concept_member
                WHERE stock_code=? ORDER BY concept_code""",item["stock_code"])
        aliases = rows(db,"SELECT alias_code,alias_name FROM fund_alias WHERE fund_code=? ORDER BY alias_code",code)
        audit = dict(db.execute("""SELECT count(*) AS index_count,
            sum(CASE WHEN member_rows>0 THEN 1 ELSE 0 END) AS available_indexes FROM concept_audit""").fetchone())
        payload = {
            "schema_version":meta["schema_version"], "fund":fund, "requested_alias":alias, "aliases":aliases,
            "window":{"start":lo,"end":hi,"holding_end":disclosures_end,
                      "performance_snapshot":meta["performance_end"],"holding_snapshot":meta["holding_end"],
                      "classification_max":meta["classification_max"]},
            "benchmark":meta["scenario_benchmark"],"industry_standard":meta["industry_standard"],
            "concept_coverage":audit,"annual":annual,"daily_nav":daily,"rotation":rotation,
            "industry_allocation":allocation,"monthly":monthly,"scenario_summary":summarize_scenarios(monthly),
            "sector_ability":summarize_sector_ability(monthly),
            "latest_holding":holding,"commentary":commentary,
        }
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='full_industry_allocation'").fetchone():
            payload["full_industry_allocation"] = rows(db,"""SELECT report_date,industry,stock_value_share
                FROM full_industry_allocation WHERE fund_code=? AND report_date BETWEEN ? AND ?
                ORDER BY report_date,industry""",code,lo,disclosures_end)
        return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset",type=Path)
    parser.add_argument("fund")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--output",type=Path)
    a = parser.parse_args()
    result = json.dumps(extract(a.dataset,a.fund,a.start,a.end),ensure_ascii=False,indent=2,allow_nan=False)
    if a.output:
        a.output.write_text(result,encoding="utf-8")
    else:
        print(result)


if __name__ == "__main__":
    main()

