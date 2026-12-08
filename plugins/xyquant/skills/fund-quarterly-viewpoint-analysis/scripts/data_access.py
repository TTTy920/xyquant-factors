"""Indexed, streaming local repository. MCP should implement DataSource, not extraction."""
import argparse,csv,gzip,json,sqlite3,sys
from pathlib import Path
from typing import Protocol
from common import digest,dumps
from manager_names import parse_managers,record_managers

def set_csv_field_limit():
    limit=sys.maxsize
    while True:
        try:
            csv.field_size_limit(limit)
            return
        except OverflowError:
            limit//=10

SCHEMA='''
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS funds(code TEXT PRIMARY KEY,name TEXT,established TEXT,investment_type TEXT,manager_original TEXT,fund_type TEXT);
CREATE TABLE IF NOT EXISTS texts(text_hash TEXT PRIMARY KEY,clean_text TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS raw_values(raw_hash TEXT PRIMARY KEY,raw_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records(record_id TEXT PRIMARY KEY,code TEXT NOT NULL REFERENCES funds(code),period TEXT NOT NULL,text_hash TEXT REFERENCES texts(text_hash),raw_hash TEXT REFERENCES raw_values(raw_hash),data_status TEXT,source_file TEXT,source_sheet TEXT,source_cell TEXT,cleaning_note TEXT,UNIQUE(code,period));
CREATE INDEX IF NOT EXISTS records_period ON records(period,code);
CREATE INDEX IF NOT EXISTS records_text ON records(period,text_hash);
CREATE INDEX IF NOT EXISTS fund_name ON funds(name);
CREATE INDEX IF NOT EXISTS fund_type ON funds(fund_type);
CREATE TABLE IF NOT EXISTS samples(sample_id TEXT PRIMARY KEY,record_id TEXT UNIQUE REFERENCES records(record_id),split TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS analyses(analysis_id TEXT PRIMARY KEY,cache_key TEXT UNIQUE NOT NULL,period TEXT NOT NULL,text_hash TEXT NOT NULL,rule_version TEXT NOT NULL,rule_hash TEXT NOT NULL,taxonomy_version TEXT NOT NULL,producer_kind TEXT NOT NULL,actual_model_id TEXT,producer_run_id TEXT NOT NULL,scope_json TEXT NOT NULL,scope_hash TEXT NOT NULL,status TEXT NOT NULL,payload_json TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS analysis_lookup ON analyses(period,text_hash,rule_hash,created_at);
CREATE TABLE IF NOT EXISTS opinions(opinion_id TEXT PRIMARY KEY,analysis_id TEXT NOT NULL REFERENCES analyses(analysis_id) ON DELETE CASCADE,object_id TEXT NOT NULL,direction TEXT,state TEXT,nature TEXT,horizon TEXT,conditional INTEGER,scope_level TEXT,detail TEXT,payload_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS opinion_filter ON opinions(object_id,direction,nature,horizon,conditional);
CREATE TABLE IF NOT EXISTS jobs(job_id INTEGER PRIMARY KEY,period TEXT,text_hash TEXT,rule_hash TEXT,model_id TEXT,status TEXT,attempt INTEGER,error TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS sessions(session_id TEXT PRIMARY KEY,state_json TEXT NOT NULL,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS quarterly_manager_lists(record_id TEXT PRIMARY KEY REFERENCES records(record_id),fund_code TEXT NOT NULL,report_period TEXT NOT NULL,manager_list_original TEXT NOT NULL,names_json TEXT NOT NULL,manager_count INTEGER NOT NULL,source_file TEXT,source_sheet TEXT,source_cell TEXT,data_version TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fund_period_managers(record_id TEXT NOT NULL REFERENCES records(record_id),fund_code TEXT NOT NULL,report_period TEXT NOT NULL,manager_name TEXT NOT NULL,manager_list_original TEXT NOT NULL,manager_count INTEGER NOT NULL,source_file TEXT,source_sheet TEXT,source_cell TEXT,data_version TEXT NOT NULL,PRIMARY KEY(record_id,manager_name));
CREATE INDEX IF NOT EXISTS manager_name_period ON fund_period_managers(manager_name,report_period,fund_code);
CREATE INDEX IF NOT EXISTS manager_fund_period ON fund_period_managers(fund_code,report_period,manager_name);
'''

class DataSource(Protocol):
    def latest_period(self)->str: ...
    def resolve_funds(self,selectors:list[str])->list[dict]: ...
    def get_record(self,code:str,period:str)->dict|None: ...
    def candidate_records(self,keyword:str,period:str,limit:int=50)->list[dict]: ...

class LocalData:
    def __init__(self,path,create=False):
        p=Path(path)
        if not create and not p.is_file():raise ValueError(f'数据库不存在：{p}')
        if create:p.parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(p);self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON');self.db.execute('PRAGMA cache_size=-16384')
        self.db.execute('PRAGMA temp_store=FILE')
        if create:self.db.executescript(SCHEMA)
        self.has_rosters=bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quarterly_manager_lists'").fetchone())
    def close(self):self.db.close()
    def meta(self,k,default=None):
        r=self.db.execute('SELECT value FROM meta WHERE key=?',(k,)).fetchone()
        return r[0] if r else default
    def setmeta(self,k,v):self.db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(k,str(v)))
    def latest_period(self):
        remote=self.meta('mcp_periods')
        return json.loads(remote)[-1] if remote else self.db.execute('SELECT max(period) FROM records').fetchone()[0]
    def periods(self):
        remote=self.meta('mcp_periods')
        return json.loads(remote) if remote else [r[0] for r in self.db.execute('SELECT DISTINCT period FROM records ORDER BY period')]
    def resolve_funds(self,selectors):
        found={}
        for q in selectors:
            q=q.strip();code=q+'.OF' if len(q)==6 and q.isdigit() else q.upper()
            rr=self.db.execute('SELECT * FROM funds WHERE code=? OR name=?',(code,q)).fetchall()
            if not rr:
                rr=self.db.execute('SELECT * FROM funds WHERE instr(name,?)>0 ORDER BY code LIMIT 21',(q,)).fetchall()
            if len(rr)!=1:
                raise ValueError(dumps({'错误':'基金未找到' if not rr else '基金名称匹配不唯一，请指定代码','输入':q,'候选':[dict(x) for x in rr]}))
            found[rr[0]['code']]=dict(rr[0])
        return list(found.values())
    def funds(self,fund_type=None):
        expected=self.meta('mcp_total_funds')
        if expected and self.db.execute('SELECT count(*) FROM funds').fetchone()[0]!=int(expected):
            raise ValueError('MCP本地库只含已取数范围；请显式指定funds，或先完整获取基金目录，不把缓存当成全库')
        if fund_type and fund_type not in ['主动权益','固收+']:raise ValueError('基金类型应为主动权益或固收+')
        return [dict(r) for r in self.db.execute('SELECT * FROM funds'+(' WHERE fund_type=?' if fund_type else '')+' ORDER BY code',(fund_type,) if fund_type else ())]
    def get_record(self,code,period):
        r=self.db.execute('SELECT r.*,f.*,t.clean_text,v.raw_json FROM records r JOIN funds f ON r.code=f.code LEFT JOIN texts t USING(text_hash) LEFT JOIN raw_values v USING(raw_hash) WHERE r.code=? AND r.period=?',(code,period)).fetchone()
        if not r:
            if self.meta('mcp_periods') and period in self.periods():
                raise ValueError('尚未取回该基金该季度的记录，请先调用query_fund_quarterly_reports：'+code+' '+period)
            return None
        d=dict(r);d['raw_text']=json.loads(d.pop('raw_json'))
        d.update(record_managers(self,d['record_id']) if self.has_rosters else {'period_manager_list':None,'period_managers':[],'manager_count':0,'co_managed':None,'manager_roster_status':'季度名单未提供','data_version':self.meta('data_version','legacy-unversioned')})
        return d
    def nearest_valid_period(self,code,period):
        if self.meta('mcp_periods'):
            r=self.db.execute('SELECT nearest FROM mcp_nearest WHERE code=? AND period=?',(code,period)).fetchone()
            if not r:raise ValueError('请先查询该报告期，以取得服务器返回的最近有效期')
            return r[0]
        r=self.db.execute('SELECT max(period) FROM records WHERE code=? AND period<=? AND text_hash IS NOT NULL',(code,period)).fetchone();return r[0]
    def candidate_records(self,keyword,period,limit=50):
        if not keyword:raise ValueError('候选关键词不能为空')
        return [dict(r) for r in self.db.execute('SELECT r.record_id,r.code,r.period,r.source_cell,f.name FROM records r JOIN funds f USING(code) JOIN texts t USING(text_hash) WHERE r.period=? AND instr(t.clean_text,?)>0 ORDER BY r.code LIMIT ?',(period,keyword,int(limit)))]
    def sample_rows(self,split=None):
        return [dict(r) for r in self.db.execute('SELECT s.*,r.code,r.period,r.text_hash FROM samples s JOIN records r USING(record_id)'+(' WHERE split=?' if split else '')+' ORDER BY sample_id',(split,) if split else ())]

def build(source,target,samples=None,test_only=False):
    if Path(target).exists():raise ValueError('目标数据库已存在；请指定新路径，避免覆盖研究结果')
    data=LocalData(target,True);db=data.db;set_csv_field_limit()
    data.setmeta('test_only',int(test_only));data.setmeta('dataset_id',digest(Path(source).name));n=0
    opener=gzip.open if str(source).endswith('.gz') else open
    try:
        with opener(source,'rt',encoding='utf-8-sig',newline='') as f:
            for r in csv.DictReader(f):
                code=r['基金代码'];t=r['清洗后文本'];th=r['文本SHA256'] or None
                if th and digest(t)!=th:raise ValueError(f'源文本哈希不一致：{r["记录ID"]}')
                if bool(t)!=bool(th):raise ValueError('有效文本与哈希状态不一致')
                raw=r.get('原始值JSON',json.dumps(r['原始文本'],ensure_ascii=False));rh=digest(raw)
                db.execute('INSERT OR IGNORE INTO funds VALUES(?,?,?,?,?,?)',(code,r['基金名称'],r['基金成立日'],r['投资类型'],r['基金经理'],r['基金类型']))
                if t:db.execute('INSERT OR IGNORE INTO texts VALUES(?,?)',(th,t))
                db.execute('INSERT OR IGNORE INTO raw_values VALUES(?,?)',(rh,raw))
                db.execute('INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)',(r['记录ID'],code,r['报告期'],th,rh,r['数据状态'],r['来源文件'],r['来源工作表'],r['来源单元格'],r.get('清洗说明','')))
                if '季度经理原始值JSON' in r:
                    raw_manager=r['季度经理原始值JSON'];names=parse_managers(json.loads(raw_manager));version=r['数据版本']
                    if data.meta('data_version') not in [None,version]:raise ValueError('单个数据源混入不同数据版本')
                    data.setmeta('data_version',version)
                    add_roster(data,r['记录ID'],code,r['报告期'],json.loads(raw_manager),r['来源文件'],r['来源工作表'],r['经理来源单元格'],version)
                n+=1
                if n%1000==0:db.commit()
        if samples:
            for r in json.loads(Path(samples).read_text(encoding='utf-8')):
                db.execute('INSERT INTO samples VALUES(?,?,?)',(r['sample_id'],r['record_id'],r['split']))
        if data.meta('data_version'):data.setmeta('dataset_id',data.meta('data_version'))
        data.setmeta('record_count',n);data.setmeta('source_csv_sha256',filehash(source));db.commit()
        return {'records':n,'funds':db.execute('SELECT count(*) FROM funds').fetchone()[0],'valid':db.execute('SELECT count(*) FROM records WHERE text_hash IS NOT NULL').fetchone()[0],'latest':data.latest_period(),'test_only':test_only}
    except Exception:
        db.rollback();data.close();Path(target).unlink(missing_ok=True);raise
    finally:
        data.close()

def filehash(p):
    import hashlib
    h=hashlib.sha256()
    with open(p,'rb') as f:
        while b:=f.read(1024*1024):h.update(b)
    return h.hexdigest()

def add_roster(data,record_id,code,period,original,source_file,source_sheet,source_cell,data_version):
    names=parse_managers(original);raw=json.dumps(original,ensure_ascii=False)
    data.db.execute('INSERT INTO quarterly_manager_lists VALUES(?,?,?,?,?,?,?,?,?,?)',(record_id,code,period,raw,json.dumps(names,ensure_ascii=False),len(names),source_file,source_sheet,source_cell,data_version))
    for name in names:data.db.execute('INSERT INTO fund_period_managers VALUES(?,?,?,?,?,?,?,?,?,?)',(record_id,code,period,name,raw,len(names),source_file,source_sheet,source_cell,data_version))
    return names

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--csv',required=True);p.add_argument('--db',required=True);p.add_argument('--samples');p.add_argument('--test-only',action='store_true');a=p.parse_args()
    try:print(dumps(build(a.csv,a.db,a.samples,a.test_only)))
    except Exception as e:print(str(e),file=sys.stderr);sys.exit(1)
