"""Local index allocation analysis, using the supplied client v2.5 rules."""
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

UNKNOWN = '未分类'


class AnalysisError(ValueError):
    def __init__(self, message, *, code='invalid_request', details=None):
        super().__init__(message)
        self.code, self.details = code, details


def day(value):
    return pd.Timestamp(value).normalize()


def text_date(value):
    return None if value is None or pd.isna(value) else day(value).date().isoformat()


def date_request(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}(?:-\d{2})?', value):
        raise AnalysisError('日期须为 YYYY-MM 或 YYYY-MM-DD')
    try:
        return pd.Period(value, freq='M') if len(value) == 7 else day(value)
    except ValueError:
        raise AnalysisError('日期无效') from None


def window(dates, requested=None, as_of=None):
    dates = sorted(set(day(d) for d in dates))
    if as_of is not None:
        limit = date_request(as_of)
        if isinstance(limit, pd.Period):limit = limit.end_time.normalize()
        dates = [d for d in dates if d <= limit]
    if requested is not None:
        selected = date_request(requested)
        dates = [d for d in dates if (d.to_period('M') == selected if isinstance(selected, pd.Period) else d == selected)]
    if not dates:
        raise AnalysisError('所选范围没有可比快照；不会用其他月份代替', code='snapshot_missing')
    return dates[-1]


def concentration(weights, basis):
    known = sorted((float(v) for v in weights if pd.notna(v)), reverse=True)
    result = {f'cr{n}': sum(known[:n]) if known else None for n in (3, 5, 10)}
    result['basis'] = basis
    hhi = sum(x*x for x in known) if known and abs(sum(known)-100) < 1e-7 else None
    result.update(hhi_0_10000=hhi, effective_count=10000/hhi if hhi else None)
    return result


class Allocation:
    def __init__(self, root=None, *, members=None, industry=None, mapping=None):
        self.root = Path(root) if root is not None else None
        self._members = members
        self._industry_input = industry
        self.mapping = mapping if mapping is not None else json.loads((self.root/'mapping.json').read_bytes())
        self._coverage = self._industry = None
        self._classification_by_month = {}

    def coverage(self):
        if self._coverage is None:
            if self._members is not None:
                d = self._members[['index', 'date']].copy()
                d['date'] = pd.to_datetime(d['date']).dt.normalize()
                d = d.drop_duplicates()
            else:
                table = pq.read_table(self.root/'members.parquet', columns=['index', 'date'])
                d = table.group_by(['index', 'date']).aggregate([('date', 'count')]).to_pandas()
                d['date'] = pd.to_datetime(d['date']).dt.normalize()
            if d[['index','date']].isna().any().any():raise AnalysisError('指数或日期字段缺失', code='invalid_data')
            self._coverage = {str(code): sorted(set(g['date'])) for code, g in d.groupby('index')}
        return self._coverage

    def industry(self):
        if self._industry is None:
            d = (self._industry_input.copy() if self._industry_input is not None
                 else pd.read_parquet(self.root/'industry.parquet', columns=['date','wind_code','sw1']))
            d = d[['date','wind_code','sw1']].copy()
            d['date'] = pd.to_datetime(d['date'], errors='coerce').dt.normalize()
            if d[['date','wind_code']].isna().any().any():raise AnalysisError('行业分类的日期或代码缺失', code='invalid_data')
            d['wind_code'] = d['wind_code'].astype(str).str.strip().str.upper()
            d['sw1'] = d['sw1'].astype('string').str.strip().replace({'':pd.NA,'0':pd.NA,'0.0':pd.NA})
            d = d.drop_duplicates()
            if d.duplicated(['date','wind_code']).any():raise AnalysisError('同日股票有冲突的申万分类', code='invalid_data')
            self._industry = d
            for date in d['date'].unique():
                stamp = day(date);period = stamp.to_period('M')
                self._classification_by_month[period] = max(stamp,self._classification_by_month.get(period,stamp))
        return self._industry

    def mapping_rows(self):
        return self.mapping.get('etfs', [])

    def names(self, code):
        return sorted({r['index_name'] for r in [*self.mapping_rows(), *self.mapping.get('indices', [])]
                       if r.get('index_code') == code and r.get('index_name')})

    def search(self, query='', limit=30):
        if not isinstance(query, str) or type(limit) is not int or not 1 <= limit <= 1000:
            raise AnalysisError('查询文字或 limit 无效')
        q = query.strip().upper()
        direct, exact, partial = [], [], []
        for code, dates in self.coverage().items():
            names = self.names(code)
            etfs = [r for r in self.mapping_rows() if r.get('index_code') == code]
            aliases = {code.upper(), *[n.upper() for n in names]}
            for r in etfs:
                aliases.update(str(r.get(k) or '').upper() for k in ('etf_code', 'exchange_code', 'etf_name'))
            aliases.discard('')
            item = {'index_code': code, 'names': names, 'first_snapshot': text_date(dates[0]),
                    'last_snapshot': text_date(dates[-1]), 'snapshot_count': len(dates), 'etfs': etfs,
                    'mapping_evidence_date': self.mapping.get('evidence_date')}
            if q == code.upper():direct.append(item)
            elif q and q in aliases:exact.append(item)
            elif not q or any(q in a for a in aliases):partial.append(item)
        matches = direct or exact or partial
        matches.sort(key=lambda v: v['index_code'])
        return {'query': query, 'total': len(matches), 'candidates': matches[:limit],
                'mapping_evidence_date': self.mapping.get('evidence_date'),
                'mapping_date_note': '映射文件未提供生效日期；仅用于定位指数，不证明历史跟踪关系' if not self.mapping.get('evidence_date') else None}

    def resolve(self, query):
        if not isinstance(query, str) or not query.strip():raise AnalysisError('请提供指数名称、指数代码或 ETF 代码')
        if query.strip().upper() in self.coverage():return query.strip().upper()
        result = self.search(query, limit=1000)
        if result['total'] != 1:
            raise AnalysisError('找到多个候选，请确认完整指数代码' if result['total'] else '没有匹配且已覆盖的指数',
                                code='ambiguous_index' if result['total'] else 'index_not_covered', details=result)
        return result['candidates'][0]['index_code']

    def classification_date(self, observation, mode):
        if mode not in ('same_month', 'previous_month'):raise AnalysisError('分类模式须为 same_month 或 previous_month')
        period = day(observation).to_period('M') - int(mode == 'previous_month')
        self.industry()
        return self._classification_by_month.get(period)

    def usable_dates(self, code, mode):
        return [d for d in self.coverage()[code] if self.classification_date(d, mode) is not None]

    def status(self, index=None):
        coverage = self.coverage()
        industry = self.industry()
        result = {'index_count': len(coverage), 'constituent_coverage': [text_date(min(min(v) for v in coverage.values())),
                 text_date(max(max(v) for v in coverage.values()))],
                'classification_dates': sorted(text_date(v) for v in industry['date'].unique()),
                'classification': '申万一级 sw1', 'mapping_evidence_date': self.mapping.get('evidence_date')}
        if index is not None:
            code = self.resolve(index)
            result['index'] = {'index_code':code,'names':self.names(code),'snapshots':[text_date(d) for d in coverage[code]],
                               'latest_formal_snapshot':text_date(max(self.usable_dates(code,'same_month'),default=None))}
        return result

    def raw(self, code, observation, mode):
        if self._members is not None:
            dates = pd.to_datetime(self._members['date']).dt.normalize()
            d = self._members.loc[(self._members['index'] == code) & (dates == observation),
                                 ['wind_code','sec_name','i_weight']].copy()
        else:
            d = pq.read_table(self.root/'members.parquet', columns=['wind_code','sec_name','i_weight'],
                              filters=[('index','=',code),('date','=',observation.date())]).to_pandas()
        if d.empty:raise AnalysisError('该指数快照没有成分记录', code='snapshot_missing')
        if d['wind_code'].isna().any():raise AnalysisError('成分证券代码缺失', code='invalid_data')
        d['wind_code'] = d['wind_code'].astype(str).str.strip().str.upper()
        original = d['i_weight'];weights = pd.to_numeric(original, errors='coerce')
        if (original.notna() & weights.isna()).any() or ((weights.notna()) & (~np.isfinite(weights) | (weights < 0))).any():
            raise AnalysisError('成分权重包含无效数值', code='invalid_data')
        d['raw_weight'] = weights;d = d.drop(columns='i_weight').drop_duplicates()
        if d.duplicated('wind_code').any():raise AnalysisError('同一快照存在冲突的成分记录', code='invalid_data')
        classification = self.classification_date(observation, mode)
        if classification is None:raise AnalysisError('该月分类尚未提供', code='classification_missing')
        labels = self.industry().loc[self.industry()['date'] == classification, ['wind_code','sw1']]
        d = d.merge(labels, on='wind_code', how='left', validate='one_to_one')
        d['sector'] = d['sw1'].fillna(UNKNOWN)
        total = d['raw_weight'].sum(min_count=1)
        eligible = d['raw_weight'].notna().all() and pd.notna(total) and total > 0 and abs(total-100) <= .1+1e-9
        return {'code': code, 'date': observation, 'classification_date': classification, 'mode': mode,
                'data': d, 'raw_sum': float(total) if pd.notna(total) else None, 'normalizable': bool(eligible)}

    def selected(self, index, date=None, as_of=None, classification_mode='same_month'):
        code = self.resolve(index)
        if date is not None:
            observation = window(self.coverage()[code], date, as_of)
        else:
            try:observation = window(self.usable_dates(code, classification_mode), None, as_of)
            except AnalysisError:
                window(self.coverage()[code], None, as_of)
                raise AnalysisError('可用成分快照没有对应月份的分类数据',code='classification_missing') from None
        return self.raw(code, observation, classification_mode)

    def view(self, raw, normalize=None, top_n=20):
        if type(top_n) is not int or not 1 <= top_n <= 500:raise AnalysisError('top_n 须为 1–500')
        normalize = raw['normalizable'] if normalize is None else normalize
        if normalize and not raw['normalizable']:raise AnalysisError('该快照不能归一化')
        d = raw['data'].copy()
        d['weight'] = d['raw_weight'] * (100/raw['raw_sum'] if normalize else 1)
        basis = 'normalized' if normalize else 'raw'
        rows = []
        for sector,g in d.groupby('sector', sort=False):
            total = g['weight'].sum(min_count=1)
            rows.append({'sector': str(sector), 'weight': float(total) if pd.notna(total) else None,
                         'constituent_count': len(g), 'missing_weight_count': int(g['weight'].isna().sum()),
                         'weight_complete': bool(g['weight'].notna().all())})
        rows.sort(key=lambda r: (r['sector'] == UNKNOWN, r['weight'] is None, -(r['weight'] or 0),r['sector']))
        rank = 0
        for r in rows:
            if r['sector'] != UNKNOWN and r['weight'] is not None:rank += 1;r['rank'] = rank
            else:r['rank'] = None
        constituents = d.sort_values(['weight','wind_code'], ascending=[False,True], na_position='last')
        items = [{'code':r.wind_code,'name':str(r.sec_name) if pd.notna(r.sec_name) else r.wind_code,
                  'sector':str(r.sector),'weight':float(r.weight) if pd.notna(r.weight) else None}
                 for r in constituents.head(top_n).itertuples()]
        prior_month = raw['date'].to_period('M')-1
        previous = [dt for dt in self.usable_dates(raw['code'],raw['mode']) if dt.to_period('M') == prior_month]
        complete = bool(d['weight'].notna().all())
        known_basis = 'complete_weights' if complete else 'known_weights_only'
        return {'index_code':raw['code'],'names':self.names(raw['code']),'snapshot_date':text_date(raw['date']),
                'classification_date':text_date(raw['classification_date']),'classification_mode':raw['mode'],
                'provisional':raw['mode']=='previous_month','latest_constituent_date':text_date(max(self.coverage()[raw['code']])),
                'latest_formal_snapshot':text_date(max(self.usable_dates(raw['code'],'same_month'),default=None)),
                'previous_calendar_month_date':text_date(max(previous,default=None)),
                'weight_basis':basis,'raw_weight_sum':raw['raw_sum'],'known_weight_sum':float(d['weight'].sum()) if d['weight'].notna().any() else None,
                'weights_complete':complete,'classification_complete':bool((d['sector']!=UNKNOWN).all()),
                'missing_weight_count':int(d['weight'].isna().sum()),'unclassified_count':int((d['sector']==UNKNOWN).sum()),
                'constituent_count':len(d),'industries':rows,'constituents':items,
                'industry_concentration':concentration([r['weight'] for r in rows if r['sector']!=UNKNOWN],known_basis),
                'constituent_concentration':concentration(d['weight'],known_basis),
                'mapping_evidence_date':self.mapping.get('evidence_date')}

    def snapshot(self, index, date=None, as_of=None, classification_mode='same_month', top_n=20):
        return self.view(self.selected(index,date,as_of,classification_mode),top_n=top_n)

    @staticmethod
    def sector_value(snapshot, sector):
        row = next((r for r in snapshot['industries'] if r['sector'] == sector), None)
        if row is not None:return row['weight'] if row['weight_complete'] else None
        return 0.0 if snapshot['classification_complete'] else None

    @classmethod
    def differences(cls, before, after):
        names = {r['sector'] for s in (before,after) for r in s['industries']}
        result = []
        for name in names:
            a,b = cls.sector_value(before,name),cls.sector_value(after,name)
            change = b-a if a is not None and b is not None else None
            result.append({'sector':name,'before_weight':a,'after_weight':b,'change_pp':change,
                           'change_bp':None if change is None else change*100,
                           'before_count':next((r['constituent_count'] for r in before['industries'] if r['sector']==name),0 if before['classification_complete'] else None),
                           'after_count':next((r['constituent_count'] for r in after['industries'] if r['sector']==name),0 if after['classification_complete'] else None)})
        return sorted(result,key=lambda r:(r['sector']==UNKNOWN,r['change_pp'] is None,-abs(r['change_pp'] or 0),r['sector']))

    def contributions(self, old, new, sector, normalized, limit):
        a,b = old['data'].copy().set_index('wind_code'),new['data'].copy().set_index('wind_code')
        if any(d['raw_weight'].isna().any() or (d['sector']==UNKNOWN).any() for d in (a,b)):
            return {'available':False,'reason':'两期存在缺失权重或未分类成分，不能完整拆解行业贡献'}
        a['weight']=a['raw_weight']*(100/old['raw_sum'] if normalized else 1)
        b['weight']=b['raw_weight']*(100/new['raw_sum'] if normalized else 1)
        categories=dict(existing_weight_change=0.0,entry=0.0,exit=0.0,classification_change=0.0)
        items=[]
        for code in sorted(set(a.index)|set(b.index)):
            x=a.loc[code] if code in a.index else None;y=b.loc[code] if code in b.index else None
            wa=float(x['weight']) if x is not None and x['sector']==sector else 0.0
            wb=float(y['weight']) if y is not None and y['sector']==sector else 0.0
            if not ((x is not None and x['sector']==sector) or (y is not None and y['sector']==sector)):continue
            category=('entry' if x is None else 'exit' if y is None else
                      'classification_change' if x['sector']!=y['sector'] else 'existing_weight_change')
            delta=wb-wa;categories[category]+=delta
            items.append({'code':code,'name':str((y if y is not None else x)['sec_name']),
                          'before_sector':str(x['sector']) if x is not None else None,
                          'after_sector':str(y['sector']) if y is not None else None,
                          'before_weight_in_sector':wa,'after_weight_in_sector':wb,'contribution_pp':delta,
                          'contribution_bp':delta*100,'category':category})
        items.sort(key=lambda r:(-abs(r['contribution_pp']),r['code']))
        total=float(b.loc[b['sector']==sector,'weight'].sum()-a.loc[a['sector']==sector,'weight'].sum())
        if abs(sum(categories.values())-total)>1e-8:raise AnalysisError('贡献分解未通过对账',code='reconciliation_failed')
        shown=items[:limit]
        return {'available':True,'sector':sector,'net_change_pp':total,'net_change_bp':total*100,
                'categories_pp':categories,'categories_bp':{k:v*100 for k,v in categories.items()},
                'items':shown,'total_contributors':len(items),'other_contributors_pp':total-sum(r['contribution_pp'] for r in shown),
                'method':'成分新增/退出优先分类；两期均存在且行业标签改变的证券，其相关净贡献全部计入行业标签变化；其余计入存量权重变化。'}

    def compare(self,index,start,end,classification_mode='same_month',sector=None,top_n=20):
        old=self.selected(index,start,None,classification_mode);new=self.selected(index,end,None,classification_mode)
        if new['date']<=old['date']:raise AnalysisError('比较期须晚于基期')
        normalized=old['normalizable'] and new['normalizable']
        a,b=self.view(old,normalized,top_n),self.view(new,normalized,top_n)
        before_codes=set(old['data']['wind_code']);after_codes=set(new['data']['wind_code'])
        result={'before':a,'after':b,'weight_basis':a['weight_basis'],'changes':self.differences(a,b),
                'added_codes':sorted(after_codes-before_codes),'removed_codes':sorted(before_codes-after_codes)}
        if sector is not None:
            self.validate_sector(sector)
            result['requested_sector_contributions']=self.contributions(old,new,sector,normalized,top_n)
        return result

    def validate_sector(self, sector):
        if not isinstance(sector,str) or sector not in set(self.industry()['sw1'].dropna())|{UNKNOWN}:
            raise AnalysisError('未识别的申万一级行业名称',code='sector_not_found',details={'sectors':sorted(set(self.industry()['sw1'].dropna()))})

    def compare_indices(self,base,comparison,date=None,as_of=None,classification_mode='same_month',top_n=20):
        a,b=self.resolve(base),self.resolve(comparison)
        if a==b:raise AnalysisError('请提供两个不同的指数')
        common=(set(self.coverage()[a])&set(self.coverage()[b]) if date is not None else
                set(self.usable_dates(a,classification_mode))&set(self.usable_dates(b,classification_mode)))
        observation=window(common,date,as_of)
        x,y=self.raw(a,observation,classification_mode),self.raw(b,observation,classification_mode)
        normalized=x['normalizable'] and y['normalizable']
        before,after=self.view(x,normalized,top_n),self.view(y,normalized,top_n)
        return {'base':before,'comparison':after,'weight_basis':before['weight_basis'],
                'difference_definition':'比较指数减基准指数','changes':self.differences(before,after)}

    def history(self,index,sector,months=6,start=None,end=None,classification_mode='same_month'):
        self.validate_sector(sector)
        if type(months) is not int or not 1<=months<=240:raise AnalysisError('months 须为 1–240')
        code=self.resolve(index)
        end_day=window(self.usable_dates(code,classification_mode),as_of=end)
        if start:
            first=date_request(start)
            first=first if isinstance(first,pd.Period) else first.to_period('M')
        else:first=None
        # An explicit ending month remains visible even if it has no published row.
        last=date_request(end) if end else end_day.to_period('M')
        last=last if isinstance(last,pd.Period) else last.to_period('M')
        if first is None:first=last-months+1
        cutoff=day(last.end_time) if not end or len(end)==7 else day(end)
        lower=day(first.start_time) if not start or len(start)==7 else day(start)
        if first>last or last.ordinal-first.ordinal>=240:raise AnalysisError('历史区间无效或超过 240 个月')
        observations=[]
        for period in pd.period_range(first,last,freq='M'):
            choices=[d for d in self.usable_dates(code,classification_mode) if d.to_period('M')==period and lower<=d<=cutoff]
            observations.append((period,self.raw(code,max(choices),classification_mode) if choices else None))
        normalize=all(r['normalizable'] for _,r in observations if r is not None)
        points=[]
        for period,r in observations:
            view=self.view(r,normalize) if r is not None else None
            points.append({'month':str(period),'snapshot_date':view['snapshot_date'] if view else None,
                           'classification_date':view['classification_date'] if view else None,
                           'weight':self.sector_value(view,sector) if view else None})
        known=[p for p in points if p['weight'] is not None]
        return {'index_code':code,'names':self.names(code),'sector':sector,'classification_mode':classification_mode,
                'weight_basis':'normalized' if normalize else 'raw','points':points,
                'first_observed':known[0] if known else None,'last_observed':known[-1] if known else None,
                'net_change_pp':known[-1]['weight']-known[0]['weight'] if len(known)>=2 else None,
                'highest':max(known,key=lambda p:p['weight']) if known else None,
                'lowest':min(known,key=lambda p:p['weight']) if known else None}
