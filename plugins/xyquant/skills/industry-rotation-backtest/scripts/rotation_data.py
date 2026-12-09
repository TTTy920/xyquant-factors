"""Read-only workbook queries. Every conclusion is tied to an immutable file hash."""
from __future__ import annotations

import hashlib
import platform
import re
from pathlib import Path

import numpy as np
import pandas as pd
from rotation_universe import UniverseData, inventory, normalize_universe, resolve_sw1_price_sheet

DIMS = ['技术面排名', '基本面排名', '资金流排名', '宏观效应排名']
SUBFACTORS = ['内生动量排名', '动量溢出排名', '领先个股动量排名', '真实业绩排名',
              '分析师预测排名', '窄基ETF资金流排名', '机构资金流向排名', '宏观效应排名']
RULE_VERSION = 'current-export-v1'
VALIDATION_VERSION = 'decision-scoped-v2'
SORT_KEYS = ['三维均值','四维均值','二维均值','基本面排名','资金流排名']
EXPLANATION_TOLERANCE = 1e-12
MECHANISMS = {
    '技术面排名': '技术面融合内部共振调整的动量与产业链景气溢出，再与领先个股信号排名平均并重排，评价趋势及其传导基础。',
    '内生动量排名': '两周行业动量乘以过去120日成分股前两个主成分解释率的两周变化倍数，反映价格趋势是否获得内部走势共振支持。',
    '动量溢出排名': '产业链上下游ROE预期变化衡量景气传导；溢出非负时叠加Psy趋势统计，负时反向使用Psy，区分不同景气背景下的趋势。',
    '领先个股动量排名': '将六类静态领先股收益差、转移熵高低组收益差、条件状态预测的信息增量与行业收益组合，捕捉个股向行业的信息传导。转移熵高本身不代表看涨。',
    '基本面排名': '真实业绩与分析师预期两套评价按历史业绩拟合度连续混合；真实业绩权重为50%至100%，分组标签不等于二选一。',
    '真实业绩排名': '行业成分权重聚合的标准化盈利意外与净利润增长分别排名合成，评价已经实现的盈利表现。',
    '分析师预测排名': '预期ROE异动股票数量占比与行业内股票8季度ROE相关性变化分别排名合成，评价前瞻改善及行业共性。',
    '资金流排名': '窄基ETF份额变动排名为主，机构资金流向排名只在ETF名次并列时排序。未执行北向与ETF动态择优合成。',
    '窄基ETF资金流排名': '行业占比严格超过80%的ETF，其份额环比比值按ETF规模加权；该指标负向使用。名次靠前不等于净流入最多，也不证明份额绝对下降。',
    '机构资金流向排名': '流入比例变化与资金和前日收益的相关性构成机构资金评价；在当前综合模型中仅用于ETF资金流排名并列的排序。',
    '宏观效应排名': 'CPI发布附近交易日行业收益表现的相对排名，表达价格对宏观信息的反应；参与同分排序，且只有入选后处于宏观前6才获得双倍基础份额。',
}
EXPLANATION_STYLE_VERSION = 'logic-first-v1'
# Conditional model meanings, not assertions that a raw component rose or fell.
# Detailed formulas remain in MECHANISMS and the methodology references.
PLAIN_LANGUAGE_LOGIC = {
    '技术面排名': '从行业自身趋势、上下游预期传导及领先个股中寻找趋势延续的支持，具体理由以本期占优子项为准。',
    '内生动量排名': '行业整体趋势与个股走势集中程度的联合信号较强，模型据此看重行业优势的延续性。',
    '动量溢出排名': '上下游盈利预期改善的传导信号较强，为行业后续表现提供外部支持。',
    '领先个股动量排名': '具备领先意义的个股近期相对表现及其向行业传导的信号较强。',
    '基本面排名': '历史盈利基础、当期盈利改善与预期盈利共性趋势形成的综合评价较好，具体理由以本期占优子项为准。',
    '真实业绩排名': '历史盈利增长与当期盈利改善的联合信号较强，体现盈利基础和业绩改善对配置的支持。',
    '分析师预测排名': '部分个股的预期盈利改善较突出，并结合行业内盈利的共同变化，体现预期改善的扩散信号。',
    '资金流排名': '模型偏好窄基ETF份额相对收缩或扩张较克制的行业，强调资金拥挤压力较低。',
    '窄基ETF资金流排名': '模型偏好窄基ETF份额相对收缩或扩张较克制的行业，强调资金拥挤压力较低。',
    '机构资金流向排名': '机构资金信号仅在ETF评价并列时帮助区分次序，不单独构成行业入选的主要理由。',
    '宏观效应排名': '行业在CPI数据发布观察窗口的相对表现较好，模型将其视为对当前宏观环境适应性较好的信号。',
}
EXPLANATION_GUIDANCE = {
    'version': EXPLANATION_STYLE_VERSION,
    'format': '每行业1–2句，通常60–100字；先给核心经济逻辑，最多选两个有本期证据的主要驱动，必要时才补不超过两个排名。',
    'evidence_use': 'model_logic_if_favorable是条件性词表，不是该行业已占优的结论；先核对本期主维度及子项证据，中等或偏弱项不得照抄为优势。',
    'scope': '默认解释全部入选行业；不逐项抄技术定义、排序小数、全部短板或基本面分组标签。权重合并简述；边界、落选及公式在用户询问时展开。',
    'boundary': '正文统一注明为模型信号解读；联合排名不证明每个原始分项均改善、ETF份额绝对下降或财报已超分析师预期。所问原始数值未提供时直接说明目前的数据无法给出明确答案。',
}
LIMITS = [
    '所有排名越小越优；排名不是原始因子得分、预测收益或实际收益贡献。',
    '本文件没有原始因子值、基本面混合比例、个股转移熵矩阵或市场事件，不能据排名推断其具体数值、正负或新闻因果。',
    '历史观点是当前底稿回溯的模型配置，不是当时实际发布文字、账户成交或已验证的实时可得性。',
    '持仓权重是调仓目标权重，非调仓日实际持仓会随收益漂移。',
]


def iso_date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        raise ValueError('日期必须含年份，使用YYYY-MM-DD；年份未知时先询问用户。')
    try:
        return pd.Timestamp(value)
    except (ValueError, TypeError) as exc:
        raise ValueError('无效日期：' + value) from exc


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return pd.Timestamp(value).strftime('%Y-%m-%d')
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return None
    return value


def records(frame):
    return clean(frame.to_dict('records'))


def metrics(values):
    s = pd.Series(values, dtype=float)
    if s.empty or s.isna().any() or not np.isfinite(s).all() or (s <= 0).any():
        raise ValueError('区间净值缺失、非有限或非正，不能计算表现。')
    r = s.pct_change(fill_method=None).iloc[1:]
    total = s.iloc[-1] / s.iloc[0] - 1
    return clean({'total_return': total,
                  'annualized_return_252': (1+total)**(252/len(r))-1 if len(r) else None,
                  'annualized_volatility_252': r.std(ddof=1)*np.sqrt(252) if len(r)>1 else None,
                  'max_drawdown': -(s/s.cummax()-1).min(),
                  'return_observations': len(r), 'units': 'decimal',
                  'drawdown_basis': '区间基点重新起算，回撤表示正的损失幅度'})


class WorkbookData:
    def __init__(self, path):
        path = Path(path).expanduser().resolve()
        self._path=path
        self.universe_id='sw_l1'
        self.universe_label='申万一级'
        self.builtin_factors_available=True
        self._universe_inventory=None
        before = (path.stat().st_size, path.stat().st_mtime_ns)
        with pd.ExcelFile(path, engine='openpyxl') as book:
            price_sheet=resolve_sw1_price_sheet(book.sheet_names)
            required = ['底层信号', '策略净值', price_sheet, '历史持仓']
            absent = set(required)-set(book.sheet_names)
            if absent:
                raise ValueError('工作簿缺少工作表：' + ', '.join(sorted(absent)))
            # Check duplicate headers before pandas can silently rename them.
            for name in required:
                header = list(next(book.book[name].iter_rows(min_row=1, max_row=1, values_only=True)))
                present = [x for x in header if x is not None]
                if len(present) != len(set(present)):
                    raise ValueError(name + '存在重复列名。')
            self.signals = pd.read_excel(book, sheet_name='底层信号')
            self.signals['来源行号'] = np.arange(2, len(self.signals)+2)
            nav = pd.read_excel(book, sheet_name='策略净值')
            prices = pd.read_excel(book, sheet_name=price_sheet)
            holdings = pd.read_excel(book, sheet_name='历史持仓')
        if before != (path.stat().st_size, path.stat().st_mtime_ns):
            raise ValueError('Excel正在更新；请保存完成后重试。')
        self.source = {'workbook': path.name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                       'signal_sheet': '底层信号', 'nav_sheet': '策略净值',
                       'price_sheet': price_sheet, 'rules_version': RULE_VERSION,
                       'universe':'sw_l1','universe_label':'申万一级',
                       'validation_version': VALIDATION_VERSION}
        if before != (path.stat().st_size, path.stat().st_mtime_ns):
            raise ValueError('Excel在读取期间更新；不能混用版本。')
        self.nav = self._date_index(nav, '策略净值')
        self.prices = self._date_index(prices, price_sheet)
        self.holdings = self._date_index(holdings, '历史持仓')
        self.nav_rows = pd.Series(np.arange(2, len(nav)+2), index=pd.to_datetime(nav.iloc[:,0])).sort_index()
        self.price_rows = pd.Series(np.arange(2, len(prices)+2), index=pd.to_datetime(prices.iloc[:,0])).sort_index()
        self._validate()
        self.dates = pd.DatetimeIndex(self.signals['调仓日期'].drop_duplicates().sort_values())
        self.aliases = {}
        self.ambiguous_aliases = set()
        for name, g in self.signals.groupby('行业名称'):
            codes = g['行业代码'].unique()
            if len(codes) == 1:
                self.aliases[name] = codes[0]
            else:
                self.ambiguous_aliases.add(name)
        self.aliases.update({c: c for c in self.prices.columns})
        for code in self.prices.columns:
            short=str(code).split('.')[0]
            if short in self.aliases and self.aliases[short]!=code:
                self.ambiguous_aliases.add(short)
            else:self.aliases[short]=code
        if '801230.SI' in self.prices:
            self.aliases.setdefault('综合', '801230.SI')
        self.industry_names=self.signals.sort_values('调仓日期').drop_duplicates('行业代码',keep='last').set_index('行业代码')['行业名称'].to_dict()
        if '801230.SI' in self.prices:self.industry_names.setdefault('801230.SI','综合')
        self._ranked = self._reconstruct()
        self._audit = None

    @staticmethod
    def _date_index(frame, label):
        if frame.empty or len(frame.columns) < 2:
            raise ValueError(label + '数据为空。')
        try:
            dates = pd.to_datetime(frame.iloc[:,0], errors='raise')
        except (ValueError, TypeError) as exc:
            raise ValueError(label + '日期格式无效。') from exc
        if dates.isna().any() or dates.duplicated().any() or (dates != dates.dt.normalize()).any():
            raise ValueError(label + '日期存在缺失、重复或非日频时间。')
        out = frame.iloc[:,1:].copy()
        out.index = pd.DatetimeIndex(dates, name='date')
        return out.sort_index()

    def _validate(self):
        s = self.signals
        required = ['调仓日期', '行业代码', '行业名称', '综合排名', '持仓权重'] + DIMS
        if not set(required).issubset(s):
            raise ValueError('底层信号缺列：' + str(sorted(set(required)-set(s))))
        if s.empty:
            raise ValueError('底层信号为空。')
        s['调仓日期'] = pd.to_datetime(s['调仓日期'], errors='raise')
        if s[required[:3]].isna().any().any() or (s['调仓日期'] != s['调仓日期'].dt.normalize()).any():
            raise ValueError('底层信号日期或行业标识缺失/无效。')
        if not s['行业代码'].map(lambda v: isinstance(v,str)).all():
            raise ValueError('行业代码必须为字符串。')
        if s.duplicated(['调仓日期','行业代码']).any():
            raise ValueError('存在重复日期行业记录，不能静默聚合。')
        self.rank_fields = [c for c in s if c.endswith('排名')]
        for col in self.rank_fields + ['持仓权重']:
            try:
                values = pd.to_numeric(s[col], errors='raise')
            except (ValueError, TypeError) as exc:
                raise ValueError(col + '含非数值或公式没有缓存。') from exc
            if np.isinf(values.dropna()).any() or s[col].map(lambda v:isinstance(v,bool)).any():
                raise ValueError(col + '含无效数值。')
            if col != '持仓权重' and (values.dropna() < 1).any():
                raise ValueError(col + '必须为正的名次。')
            s[col] = values
        if s[['综合排名','持仓权重']].isna().any().any() or (s['持仓权重'] < 0).any():
            raise ValueError('综合排名/持仓权重缺失或权重为负。')
        if not set(['行业轮动策略','中证800R']).issubset(self.nav):
            raise ValueError('策略净值必须含行业轮动策略和中证800R。')
        for frame, cols, positive in [(self.prices, self.prices.columns, True),
                                      (self.nav, ['行业轮动策略','中证800R'], True),
                                      (self.holdings,self.holdings.columns,False)]:
            for col in cols:
                frame[col] = pd.to_numeric(frame[col], errors='raise')
                valid = frame[col].dropna()
                invalid_sign = (valid <= 0).any() if positive else (valid < 0).any()
                if np.isinf(valid).any() or invalid_sign:
                    raise ValueError(str(col) + '包含无效行情/权重。')
        missing_codes = set(s['行业代码'])-set(self.prices)
        if missing_codes:
            raise ValueError('附表缺少策略行业行情：' + str(sorted(missing_codes)))
        if not set(self.nav.index).issubset(self.prices.index):
            raise ValueError('策略净值日期缺少对应行情日期。')
        if not set(s['调仓日期']).issubset(self.prices.index):
            raise ValueError('调仓日缺少对应行情日期。')
        self.signals = s.sort_values(['调仓日期','综合排名']).reset_index(drop=True)

    def _reconstruct(self):
        s = self.signals.copy()
        pct = s.groupby('调仓日期')[DIMS].rank(pct=True)
        for c in DIMS:
            s[c+'_百分位'] = pct[c]
        s['三维均值'] = pct[DIMS[:3]].mean(axis=1).fillna(9999)
        # Preserve the exported calculation, including its summation order. Rounding
        # these means before sorting would change historical boundary selections.
        s['四维均值'] = pct[[DIMS[0],DIMS[1],DIMS[3],DIMS[2]]].mean(axis=1).fillna(9999)
        s['二维均值'] = pct[DIMS[1:3]].mean(axis=1).fillna(9999)
        s = s.sort_values(['调仓日期',*SORT_KEYS], kind='stable')
        s['重建综合排名'] = s.groupby('调仓日期').cumcount()+1
        s['重建权重'] = (s['重建综合排名'] <= 6).astype(float)*np.where(s['宏观效应排名'] <= 6, 2., 1.)
        s['重建权重'] /= s.groupby('调仓日期')['重建权重'].transform('sum')
        return s

    def _audit_day(self, day):
        g = self._ranked[self._ranked['调仓日期'] == day]
        failures = []
        structure = (len(g) >= 6 and
                     np.array_equal(np.sort(g['综合排名'].to_numpy()),np.arange(1,len(g)+1)) and
                     '801230.SI' not in set(g['行业代码']))
        if not structure:
            failures.append('行业不足6个、综合名次非连续整数1至N或行业轮动模型意外包含综合行业')
        mismatches = g[g['综合排名'] != g['重建综合排名']]
        full_order = structure and mismatches.empty
        if not full_order:
            failures.append('综合排名与三维/四维/二维及末级排序重建不符')
        recorded = set(g.loc[g['综合排名']<=6,'行业代码'])
        reconstructed = set(g.loc[g['重建综合排名']<=6,'行业代码'])
        held = set(g.loc[g['持仓权重']>0,'行业代码'])
        selection = structure and recorded == reconstructed == held
        if not selection:
            failures.append('前6入选集合与规则重建或实际目标持仓不符')
        units = (g['综合排名']<=6).astype(float)*np.where(g['宏观效应排名']<=6,2.,1.)
        expected_weights = units / units.sum() if units.sum() else units
        weights = (structure and np.allclose(g['持仓权重'],expected_weights,atol=1e-10,rtol=0) and
                   abs(g['持仓权重'].sum()-1)<=1e-10 and len(held)==6)
        if not weights:
            failures.append('权重与前6入选、宏观前6翻倍规则不符')
        holdings = False
        if day not in self.holdings.index:
            failures.append('历史持仓表缺少该日期')
        else:
            h = self.holdings.loc[day]
            expected = g.set_index('行业名称')['持仓权重']
            if expected.index.has_duplicates or set(h.index) != set(expected.index):
                failures.append('历史持仓与底层信号行业集合不一致')
            elif not np.allclose(h.reindex(expected.index),expected,atol=1e-10,rtol=0,equal_nan=False):
                failures.append('历史持仓与底层信号权重不一致')
            else:
                holdings = True
        portfolio = selection and weights and holdings
        boundary = structure and bool((g.loc[g['综合排名'].isin([6,7]),'综合排名'] ==
                                       g.loc[g['综合排名'].isin([6,7]),'重建综合排名']).all())
        warnings = []
        if not full_order and portfolio:
            warnings.append('全体名次存在差异，但入选集合、宏观目标权重与历史持仓通过；可解释配置，不能据重建断言不一致名次的精确先后。')
        if portfolio and not boundary:
            warnings.append('文件第6/7名身份未与重建一致；不能将文件第6名称为已验证的入选边界。')
        return {'passed': not failures, 'date': clean(day), 'failures': failures,
                'structure_passed': bool(structure), 'full_order_passed': bool(full_order),
                'selection_passed': bool(selection), 'boundary_order_passed': bool(boundary),
                'weights_passed': bool(weights), 'holdings_passed': bool(holdings),
                'portfolio_passed': bool(portfolio), 'explanation_allowed': bool(portfolio),
                'rank_mismatches': records(mismatches[['行业代码','行业名称','来源行号','综合排名','重建综合排名',*SORT_KEYS]]),
                'warnings': warnings,
                'scope': '分别检查全序、前6入选集合、6/7名次、宏观目标权重及历史持仓；不含上游原始因子重算'}

    def audit(self):
        if self._audit is None:
            checks = [self._audit_day(d) for d in self.dates]
            failed = [a for a in checks if not a['passed']]
            portfolio_failed = [a for a in checks if not a['portfolio_passed']]
            extra = self.holdings.index.difference(self.dates)
            self._audit = {'passed': not failed and not len(extra), 'dates_checked': len(checks),
                           'portfolio_passed': not portfolio_failed and not len(extra),
                           'portfolio_failed_dates': len(portfolio_failed),
                           'failed_dates': len(failed), 'failures': failed[:100],
                           'extra_holding_dates': clean(list(extra)),
                           'failure_details_truncated': len(failed)>100,
                           'scope': checks[0]['scope']}
        return self._audit

    def metadata(self):
        availability = {}
        for c in self.rank_fields:
            valid = self.signals.loc[self.signals[c].notna(),'调仓日期']
            availability[c] = {'first': clean(valid.min()) if len(valid) else None,
                               'last': clean(valid.max()) if len(valid) else None,
                               'missing_rows': int(self.signals[c].isna().sum()), 'direction':'lower'}
        if self._universe_inventory is None:
            self._universe_inventory=inventory(self._path,expected_sha256=self.source['sha256'])
        return {'source': self.source,'universe':'sw_l1','universe_label':'申万一级',
                'universe_catalog':self._universe_inventory,
                'coverage': {'signals': clean([self.dates.min(),self.dates.max()]),
                             'nav':clean([self.nav.index.min(),self.nav.index.max()]),
                             'prices':clean([self.prices.index.min(),self.prices.index.max()])},
                'signal_rows':len(self.signals), 'rebalance_dates':len(self.dates),
                'signal_industries':sorted(self.signals['行业代码'].unique().tolist()),
                'price_industries':list(self.prices.columns),
                'price_only_industries':sorted(set(self.prices)-set(self.signals['行业代码'])),
                'rank_fields':self.rank_fields, 'factor_availability':availability,
                'industries': records(self.signals[['行业代码','行业名称']].drop_duplicates()),
                'supports': {'views':True,'history':True,'model_explanation':True,'stored_strategy_nav':True,
                             'rank_based_factor_backtests':True,'custom_backtests':True,
                             'raw_factor_values':False,'additive_factor_attribution':False},
                'validation':self.audit(),
                'runtime':{'python':platform.python_version(),'pandas':pd.__version__,'numpy':np.__version__},
                'limits':LIMITS}

    def for_universe(self, universe):
        key=normalize_universe(universe)
        if key=='sw_l1':return self
        result=UniverseData(self._path,key,expected_sha256=self.source['sha256'])
        if 'transport' in self.source:result.source['transport']=self.source['transport']
        return result

    def resolve(self, industry, allow_prices=False):
        if industry in self.ambiguous_aliases:
            raise ValueError('行业名称不唯一，请明确行业代码。')
        code = self.aliases.get(industry)
        if code is None:
            raise ValueError('行业名称/代码无精确匹配，请从metadata的行业列表确认。')
        if not allow_prices and code not in set(self.signals['行业代码']):
            raise ValueError('该行业只有附表行情，没有行业轮动模型历史排名或持仓，不能视为0分/零持仓记录。')
        return code

    def _period(self, start, end):
        a, b = iso_date(start), iso_date(end or start)
        if a > b:
            raise ValueError('起始日期晚于结束日期。')
        latest = max(self.dates.max(),self.nav.index.max())
        if a < self.dates.min() or b > latest:
            raise ValueError(f'请求超出工作簿观点覆盖范围{self.dates.min():%Y-%m-%d}至{latest:%Y-%m-%d}。')
        return a, b

    def _period_dates(self, start, end, basis):
        a,b = self._period(start,end)
        if basis == 'signal':
            prior = self.dates[self.dates <= a][-1]
            dates = self.dates[(self.dates >= prior)&(self.dates <= b)]
        elif basis == 'return':
            trading = self.nav.index[(self.nav.index >= a)&(self.nav.index <= b)]
            if len(trading) == 0:
                raise ValueError('期间没有净值交易日，不能查询当日收益归属配置。')
            indices = self.dates.searchsorted(trading,side='left')-1
            if (indices<0).any():
                raise ValueError('首个信号日之前没有可用配置；首日仅作净值初始化。')
            dates = self.dates[np.unique(indices)]
        else:
            raise ValueError('basis必须是signal或return。')
        return a,b,dates

    def views(self, start, end=None, basis='signal'):
        a,b,dates = self._period_dates(start,end,basis)
        items=[]
        for day in dates:
            g=self.signals[self.signals['调仓日期']==day]
            selected=g[g['持仓权重']>0]
            previous=self.dates[self.dates<day]
            old=self.signals[(self.signals['调仓日期']==previous[-1])&(self.signals['持仓权重']>0)] if len(previous) else self.signals.iloc[:0]
            oldw=old.set_index('行业代码')['持仓权重'].to_dict()
            neww=selected.set_index('行业代码')['持仓权重'].to_dict()
            effective=self.prices.index[self.prices.index>day]
            items.append({'signal_date':clean(day),'carried_into_period':bool(day<a),
                          'first_return_date':clean(effective[0]) if len(effective) else None,
                          'holdings':records(selected),
                          'entered':sorted(set(neww)-set(oldw)), 'exited':sorted(set(oldw)-set(neww)),
                          'weight_changes':{c:neww.get(c,0)-oldw.get(c,0) for c in sorted(set(neww)|set(oldw))},
                          'validation':self._audit_day(day)})
        return clean({'source':self.source,'requested_start':a,'requested_end':b,'basis':basis,
                      'complete':True,'count':len(items),'items':items,'limits':LIMITS})

    def history(self, industry, start=None, end=None, held_only=False):
        code=self.resolve(industry)
        start=start or self.dates.min().strftime('%Y-%m-%d')
        end=end or self.dates.max().strftime('%Y-%m-%d')
        a,b,dates=self._period_dates(start,end,'signal')
        g=self.signals[(self.signals['行业代码']==code)&self.signals['调仓日期'].isin(dates)].copy()
        available=set(g['调仓日期'])
        held=int((g['持仓权重']>0).sum())
        if held_only:
            g=g[g['持仓权重']>0]
        g['沿用至期间起点']=g['调仓日期']<a
        return clean({'source':self.source,'industry_code':code,'requested_start':a,'requested_end':b,
                      'complete':True,'count':len(g),'held_signal_count':held,
                      'missing_signal_dates':list(dates.difference(pd.DatetimeIndex(list(available)))),
                      'items':records(g),'held_only':held_only,'limits':LIMITS})

    @staticmethod
    def _compare_sort_keys(row, other):
        """Keep exported order intact, but never narrate an epsilon as an advantage."""
        exact_first, first, direction = None, None, 0
        for key in SORT_KEYS:
            u,v = row[key],other[key]
            u = float('inf') if pd.isna(u) else u
            v = float('inf') if pd.isna(v) else v
            if u == v:
                continue
            if exact_first is None:
                exact_first = key
            if key in SORT_KEYS[:3] and abs(u-v)<=EXPLANATION_TOLERANCE:
                continue
            first, direction = key, (-1 if u<v else 1)
            break
        exported_direction = np.sign(row['综合排名']-other['综合排名'])
        return {'first_different_sort_key':first,
                'first_exact_different_sort_key':exact_first,
                'pair_order_verified':bool(direction==0 or direction==exported_direction),
                'all_sort_keys_tied': first is None,
                'numerical_tie_at_earlier_key':exact_first!=first,
                'comparison_tolerance':EXPLANATION_TOLERANCE,
                'floating_tie_note':('极小计算差异不构成经济优势；更早键存在浮点微差时，后续键仅提供稳定比较，不能称为原计算实际决胜项。比较与文件方向不同时，精确先后只按文件记录。'
                                     if exact_first!=first or (direction and direction!=exported_direction) else None)}

    def explain(self, date, industry=None):
        day=self._period_dates(date,None,'signal')[2][-1]
        audit=self._audit_day(day)
        if not audit['explanation_allowed']:
            raise ValueError('配置决策校验失败，禁止断言选中原因：'+'；'.join(audit['failures']))
        g=self._ranked[self._ranked['调仓日期']==day].sort_values('综合排名')
        cutoff=g[g['综合排名']==6].iloc[0]
        target=g if industry is None else g[g['行业代码']==self.resolve(industry)]
        if target.empty:
            raise ValueError('该期无该行业记录，不能解释缺失记录。')
        items=[]
        for _,r in target.iterrows():
            comparison=[]
            for col in DIMS:
                p,q=r[col+'_百分位'],cutoff[col+'_百分位']
                comparison.append({'dimension':col,'rank':r[col],'percentile':p,'cutoff_rank':cutoff[col],
                                   'percentile_gap_positive_is_weaker':p-q,
                                   'role':'主排序' if col in DIMS[:3] else '同分排序及入选后权重',
                                   'mechanism':MECHANISMS[col]})
            nvalid=int(r[DIMS[:3]].notna().sum())
            contributions=[{'dimension':c,'value':r[c+'_百分位']/nvalid} for c in DIMS[:3] if pd.notna(r[c])]
            mechanisms=[]
            for col in [*DIMS,*[x for x in SUBFACTORS if x not in DIMS]]:
                v=r.get(col,np.nan)
                mechanisms.append({'field':col,'rank':v,
                                   'relative_evidence':'该维度无可用记录' if pd.isna(v) else '相对靠前' if v<=6 else '相对靠后' if v>len(g)-6 else '中间位置',
                                   'model_logic_if_favorable':None if pd.isna(v) else PLAIN_LANGUAGE_LOGIC[col],
                                   'mechanism':MECHANISMS[col]})
            selected=r['持仓权重']>0
            weight_reason=('入选且宏观前6：2份基础权重归一化' if r['宏观效应排名']<=6 else '入选且非宏观前6：1份基础权重归一化') if selected else '未进入综合前6；宏观排名不会独立产生仓位'
            items.append({'record':{c:r[c] for c in self.signals.columns},
                          'selected':bool(selected),'selection_rule':'综合全部排序后前6入选',
                          'score_from_ranks_not_raw_factor':{k:r[k] for k in SORT_KEYS[:3]},
                          'available_primary_dimensions':nvalid,
                          'primary_score_components_not_return_contributions':contributions,
                          'mechanisms_and_evidence':mechanisms,
                          'cutoff_comparison':{'industry':cutoff['行业名称'],'source_row':cutoff['来源行号'],
                                               'boundary_order_verified':audit['boundary_order_passed'],
                                               'primary_mean_gap_positive_is_weaker':(r['三维均值']-cutoff['三维均值'] if abs(r['三维均值']-cutoff['三维均值'])>EXPLANATION_TOLERANCE else 0.),
                                               **self._compare_sort_keys(r,cutoff),
                                               'dimensions':comparison},
                          'weight_reason':weight_reason})
        first_out=g[g['综合排名']==7]
        boundary={'recorded_rank_6':{c:cutoff[c] for c in self.signals.columns},
                  'recorded_rank_7':None, 'boundary_order_verified':audit['boundary_order_passed'],
                  'comparison':None}
        if len(first_out):
            other=first_out.iloc[0]
            boundary.update(recorded_rank_7={c:other[c] for c in self.signals.columns},
                            comparison=self._compare_sort_keys(cutoff,other))
        return clean({'source':self.source,'query_date':date,'signal_date':day,'validation':audit,
                      'explanation_guidance':EXPLANATION_GUIDANCE,
                      'selection_boundary':boundary,'items':items,'complete':True,'limits':LIMITS})

    def strategy_performance(self, start, end):
        a,b=iso_date(start),iso_date(end)
        if a>b or a<self.nav.index.min() or b>self.nav.index.max():
            raise ValueError('请求期间超出策略净值覆盖范围或日期倒置。')
        days=self.nav.index[(self.nav.index>=a)&(self.nav.index<=b)]
        if not len(days):
            raise ValueError('期间没有交易日。')
        before=self.nav.index[self.nav.index<days[0]]
        base=before[-1] if len(before) else days[0]
        s=self.nav.loc[base:days[-1],['行业轮动策略','中证800R']]
        if s.isna().any().any():
            raise ValueError('区间策略或基准净值缺失。')
        strategy,benchmark=metrics(s.iloc[:,0]),metrics(s.iloc[:,1])
        excess=(1+s.iloc[:,0].pct_change(fill_method=None)-s.iloc[:,1].pct_change(fill_method=None)).fillna(1).cumprod()
        navcheck=None
        if '轮动策略超额' in self.nav:
            exported=self.nav.loc[s.index,'轮动策略超额']
            if exported.isna().any() or (exported<=0).any():
                raise ValueError('导出超额净值无效。')
            delta=float((excess-exported/exported.iloc[0]).abs().max())
            navcheck={'passed':delta<1e-8,'max_abs_difference':delta}
        daily=[]
        returns=s.pct_change(fill_method=None).fillna(0.)
        for day,row in s.iterrows():
            daily.append({'date':day,'period_nav':row.iloc[0]/s.iloc[0,0],
                          'benchmark_nav':row.iloc[1]/s.iloc[0,1],
                          'return':returns.loc[day].iloc[0],
                          'benchmark_return':returns.loc[day].iloc[1],
                          'is_baseline':bool(day==base),'source_row':self.nav_rows.loc[day]})
        result={'source':self.source,'requested_start':a,'requested_end':b,'baseline_close':base,
                      'first_return_date':s.index[1] if len(s)>1 else None,'last_close':days[-1],
                      'source_rows':{'baseline':self.nav_rows.loc[base],'last':self.nav_rows.loc[days[-1]]},
                      'strategy':strategy,'benchmark':benchmark,
                      'arithmetic_excess':strategy['total_return']-benchmark['total_return'],
                      'daily_compounded_excess':metrics(excess), 'exported_excess_validation':navcheck,
                      'period_method':'包括起始日收益，以此前交易日收盘为基点；数据首日仅作初始化。',
                      'basis':'工作簿内行业轮动策略净值；费用遵循表内口径，为零费用。',
                      'chart_label':'行业轮动策略','daily':daily,
                      'validation':self.audit()}
        from rotation_evaluation import evaluate_result
        result['evaluation']=evaluate_result(result,self.prices.index)
        return clean(result)
