"""Synthetic source rows and the public v1 table schema; no customer data."""
import json,sqlite3

def create(path):
    db=sqlite3.connect(path);db.executescript(SCHEMA)
    def put(table, **row):
        db.execute('INSERT INTO '+table+'('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
    meta=dict(schema_version='1',start_date='2000-01-01',performance_end='2026-01-06',holding_end='2026-01-06',
              classification_min='2025-12-31',classification_max='2025-12-31',scenario_benchmark='885001.WI',
              industry_standard='申万一级（2021版）',classification_path='D:/private/maintainer/source.csv')
    for k,v in meta.items():put('metadata',key=k,value=json.dumps(v,ensure_ascii=False))
    for n,prices in enumerate(((100,110,120,130),(100,120,140,150),(100,110,120,130)),1):
        code='90000'+str(n)+'.OF'
        put('fund',fund_code=code,fund_name='合成基金'+str(n),inception_date='2020-01-01')
        put('annual',fund_code=code,year=2026,start_date='2026-01-01',end_date='2026-01-06',nav_start_date='2025-12-31',
            nav_end_date='2026-01-06',fund_return=prices[-1]/prices[0]-1,peer_group='合成同类',peer_rank=n,
            peer_count=3,peer_median=.3,is_partial=0)
        for day,price in zip(('2025-12-31','2026-01-02','2026-01-05','2026-01-06'),prices):
            put('daily_nav',fund_code=code,date=day,nav=price)
    for day,price in zip(('2025-12-31','2026-01-02','2026-01-05','2026-01-06'),(100,101,102,103)):
        put('market_calendar',date=day);put('benchmark_daily',date=day,close=price)
    put('fund_alias',alias_code='900009.OF',fund_code='900001.OF',alias_name='合成份额C')
    put('classification',fund_code='900001.OF',report_date='2025-12-31',fund_name='合成历史名称')
    put('monthly',fund_code='900001.OF',month='2026-01',nav_start_date='2025-12-31',nav_end_date='2026-01-06',fund_return=.3,benchmark_return=.03,excess_return=.27)
    put('scenario_month',month='2026-01',market='上涨',size='大盘',growth_value='成长',sector_first='科技',sector_second='科技')
    put('rotation',fund_code='900001.OF',report_date='2026-01-02',stock_score=1,buy_score=1,sell_score=1)
    put('industry_window',report_date='2026-01-02',industry='电子',window_start='2026-01-02',window_end='2026-03-31')
    put('industry_allocation',fund_code='900001.OF',report_date='2026-01-02',industry='电子',stock_value_share=.25)
    put('full_industry_allocation',fund_code='900001.OF',report_date='2026-01-02',industry='电子',stock_value_share=.35)
    put('latest_holding',fund_code='900001.OF',report_date='2026-01-02',holding_rank=1,stock_code='999999.SZ',stock_name='合成股票',nav_weight=.05)
    put('concept_member',stock_code='999999.SZ',concept_code='TEST',concept_name='合成概念',snapshot_date='2026-01-02')
    put('concept_audit',concept_code='TEST',concept_name='合成概念',wind_error=0,member_rows=1)
    put('commentary',fund_code='900001.OF',report_date='2026-01-02',report_type='Q4',market_analysis='完整原文\n保留条件。',market_outlook=None)
    db.commit();db.close()

SCHEMA = 'CREATE TABLE annual (fund_code TEXT, year INTEGER, start_date TEXT, end_date TEXT, nav_start_date TEXT,\n    nav_end_date TEXT, fund_return REAL, is_partial INTEGER, classification_date TEXT,\n    category TEXT, sector TEXT, style TEXT, size TEXT, peer_group TEXT, peer_rank INTEGER,\n    peer_count INTEGER, peer_median REAL, outrank_rate REAL, PRIMARY KEY(fund_code,year)) WITHOUT ROWID;\nCREATE TABLE benchmark_daily (date TEXT PRIMARY KEY, close REAL NOT NULL) WITHOUT ROWID;\nCREATE TABLE classification (fund_code TEXT, report_date TEXT, fund_name TEXT, category TEXT,\n    sector TEXT, style TEXT, size TEXT, PRIMARY KEY(fund_code,report_date)) WITHOUT ROWID;\nCREATE TABLE commentary (fund_code TEXT, report_date TEXT, report_type TEXT, managers TEXT,\n    market_analysis TEXT, market_outlook TEXT, analysis_source TEXT, outlook_source TEXT,\n    PRIMARY KEY(fund_code,report_date,report_type)) WITHOUT ROWID;\nCREATE TABLE concept_audit (concept_code TEXT PRIMARY KEY, concept_name TEXT,\n    wind_error INTEGER, member_rows INTEGER) WITHOUT ROWID;\nCREATE TABLE concept_member (stock_code TEXT, concept_code TEXT, concept_name TEXT, snapshot_date TEXT,\n    vendor_date TEXT, PRIMARY KEY(stock_code,concept_code)) WITHOUT ROWID;\nCREATE TABLE daily_nav (fund_code TEXT, date TEXT, nav REAL NOT NULL,\n    PRIMARY KEY(fund_code,date)) WITHOUT ROWID;\nCREATE TABLE full_industry_allocation (fund_code TEXT, report_date TEXT, industry TEXT,\n    stock_value_share REAL NOT NULL, PRIMARY KEY(fund_code,report_date,industry)) WITHOUT ROWID;\nCREATE TABLE fund (fund_code TEXT PRIMARY KEY, fund_name TEXT, inception_date TEXT,\n    end_date TEXT, company TEXT, first_nav_date TEXT, last_nav_date TEXT) WITHOUT ROWID;\nCREATE TABLE fund_alias (alias_code TEXT PRIMARY KEY, fund_code TEXT, alias_name TEXT) WITHOUT ROWID;\nCREATE TABLE industry_allocation (fund_code TEXT, report_date TEXT, industry TEXT,\n    stock_value_share REAL, nav_weight REAL, top10_weight REAL, change_weight REAL,\n    PRIMARY KEY(fund_code,report_date,industry)) WITHOUT ROWID;\nCREATE TABLE industry_window (report_date TEXT, industry TEXT, window_start TEXT, window_end TEXT,\n    base_trade_date TEXT, end_trade_date TEXT, industry_return REAL, industry_score REAL,\n    ranked_industries INTEGER, PRIMARY KEY(report_date,industry)) WITHOUT ROWID;\nCREATE TABLE latest_holding (fund_code TEXT, report_date TEXT, holding_rank INTEGER, stock_code TEXT,\n    stock_name TEXT, industry TEXT, stock_value_share REAL, nav_weight REAL, published_date TEXT,\n    PRIMARY KEY(fund_code,report_date,holding_rank)) WITHOUT ROWID;\nCREATE TABLE manager_tenure (fund_code TEXT, manager_id TEXT, manager_name TEXT, start_date TEXT,\n    end_date TEXT, PRIMARY KEY(fund_code,manager_id,start_date)) WITHOUT ROWID;\nCREATE TABLE market_calendar (date TEXT PRIMARY KEY) WITHOUT ROWID;\nCREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;\nCREATE TABLE monthly (fund_code TEXT, month TEXT, nav_start_date TEXT, nav_end_date TEXT,\n    fund_return REAL, benchmark_return REAL, excess_return REAL, PRIMARY KEY(fund_code,month)) WITHOUT ROWID;\nCREATE TABLE rotation (fund_code TEXT, report_date TEXT, top10_count INTEGER, top10_stock_share REAL,\n    top10_nav_weight REAL, mapped_weight REAL, switch_rate REAL, stock_score REAL, buy_score REAL,\n    sell_score REAL, stock_score_coverage REAL, buy_score_coverage REAL, sell_score_coverage REAL,\n    PRIMARY KEY(fund_code,report_date)) WITHOUT ROWID;\nCREATE TABLE scenario_month (month TEXT PRIMARY KEY, market_end_date TEXT, benchmark_return REAL,\n    market TEXT, size TEXT, growth_value TEXT, sector_first TEXT, sector_second TEXT,\n    style_source TEXT) WITHOUT ROWID;\n'
