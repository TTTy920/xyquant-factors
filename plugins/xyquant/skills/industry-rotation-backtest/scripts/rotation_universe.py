"""Read-only, explicitly mapped industry universes; no factor generation or transfer."""
from __future__ import annotations

import copy
import hashlib
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pandas as pd


UNIVERSES = {
    'sw_l1': ('申万一级', '附_申万行业信息', '一级'),
    'sw_l2': ('申万二级', '附_申万行业信息', '二级'),
    'citic_l1': ('中信一级', '附_中信行业信息', '一级'),
    'citic_l2': ('中信二级', '附_中信行业信息', '二级'),
}


def normalize_universe(value=None):
    value = 'sw_l1' if value is None else str(value).strip().lower()
    aliases = {label: key for key, (label, _, _) in UNIVERSES.items()}
    aliases.update({label + '行业': key for key, (label, _, _) in UNIVERSES.items()})
    aliases.update({key: key for key in UNIVERSES})
    if value not in aliases:
        raise ValueError('行业体系必须为sw_l1/申万一级、sw_l2/申万二级、citic_l1/中信一级或citic_l2/中信二级。')
    return aliases[value]


def universe_label(value):
    return UNIVERSES[normalize_universe(value)][0]


def resolve_sw1_price_sheet(sheet_names):
    matches = [name for name in ['附_申万一级行业指数走势', '附_行业指数走势'] if name in sheet_names]
    if len(matches) != 1:
        raise ValueError('申万一级行情表缺失或新旧表同时存在；须唯一指定附_申万一级行业指数走势或附_行业指数走势。')
    return matches[0]


def _stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


@contextmanager
def _snapshot(path, expected_sha256=None):
    path = Path(path).expanduser().resolve()
    before = _stamp(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if expected_sha256 is not None and digest.lower() != str(expected_sha256).lower():
        raise ValueError('工作簿SHA-256与预期版本不一致，不能混用数据快照。')
    if before != _stamp(path):
        raise ValueError('Excel正在更新；请保存完成后重试。')
    with pd.ExcelFile(path, engine='openpyxl') as book:
        yield book, {'workbook': path.name, 'sha256': digest}
    if before != _stamp(path) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError('Excel在读取期间更新；不能混用版本。')


def _read(book, name, cache):
    if name not in book.sheet_names:
        raise ValueError('工作簿缺少工作表：' + name)
    if name not in cache:
        header = list(next(book.book[name].iter_rows(min_row=1, max_row=1, values_only=True)))
        present = [x for x in header if x is not None]
        if len(present) != len(set(present)):
            raise ValueError(name + '存在重复列名。')
        cache[name] = pd.read_excel(book, sheet_name=name)
    return cache[name].copy()


def _date_index(frame, label):
    if frame.empty or len(frame.columns) < 2:
        raise ValueError(label + '数据为空。')
    if frame.iloc[:, 0].map(lambda value: isinstance(value, (int, float, bool, np.number))).any():
        raise ValueError(label + '日期必须是Excel日期或明确的日期文本，不能是未说明单位的数字。')
    try:
        dates = pd.to_datetime(frame.iloc[:, 0], errors='raise')
    except (ValueError, TypeError) as exc:
        raise ValueError(label + '日期格式无效。') from exc
    if dates.isna().any() or dates.duplicated().any() or (dates != dates.dt.normalize()).any():
        raise ValueError(label + '日期存在缺失、重复或非日频时间。')
    out = frame.iloc[:, 1:].copy()
    out.index = pd.DatetimeIndex(dates, name='date')
    return out.sort_index()


def _numeric(frame, label):
    for code in frame:
        if frame[code].map(lambda value: isinstance(value, bool)).any():
            raise ValueError(label + '含布尔值行情：' + str(code))
        try:
            frame[code] = pd.to_numeric(frame[code], errors='raise')
        except (ValueError, TypeError) as exc:
            raise ValueError(label + '含非数值行情或公式没有缓存：' + str(code)) from exc
        valid = frame[code].dropna()
        if np.isinf(valid).any() or (valid <= 0).any():
            raise ValueError(label + '含非有限或非正行情：' + str(code))
    return frame


def _date(value):
    return None if value is None or pd.isna(value) else pd.Timestamp(value).strftime('%Y-%m-%d')


def _coverage(frame):
    return [_date(frame.index.min()), _date(frame.index.max())] if frame is not None and len(frame) else [None, None]


def _mapping_pairs(frame, code_col, name_col, label):
    if not {code_col, name_col}.issubset(frame):
        raise ValueError(label + '缺少映射列：' + code_col + '/' + name_col)
    pairs = frame[[code_col, name_col]].dropna(how='all').drop_duplicates()
    if pairs.empty or pairs.isna().any().any():
        raise ValueError(label + '行业映射为空或代码/名称缺失。')
    for column in pairs:
        if not pairs[column].map(lambda v: isinstance(v, str) and bool(v.strip()) and v == v.strip()).all():
            raise ValueError(label + '行业代码和名称必须为无首尾空格的非空字符串。')
    return pairs


def _mapping(frame, code_col, name_col, label):
    pairs = _mapping_pairs(frame, code_col, name_col, label)
    if pairs[code_col].duplicated().any():
        raise ValueError(label + '同一行业代码映射多个名称，不能静默选择。')
    return dict(pairs.itertuples(index=False, name=None))


def _signal_mapping(frame):
    """Legacy signals may record historical renames; use the latest dated name."""
    pairs = _mapping_pairs(frame, '行业代码', '行业名称', '底层信号')
    mapping = dict(pairs.itertuples(index=False, name=None))
    renamed = pairs.loc[pairs['行业代码'].duplicated(keep=False), '行业代码'].unique()
    if len(renamed) and '调仓日期' not in frame:
        raise ValueError('底层信号同一代码存在历史更名但缺少调仓日期，无法确定最新名称。')
    for code in renamed:
        history = frame.loc[frame['行业代码'] == code, ['调仓日期', '行业名称']].copy()
        if history['调仓日期'].map(lambda v: isinstance(v, (int, float, bool, np.number))).any():
            raise ValueError('底层信号历史更名日期无效。')
        history['调仓日期'] = pd.to_datetime(history['调仓日期'], errors='raise')
        if history['调仓日期'].isna().any():
            raise ValueError('底层信号历史更名缺少调仓日期，无法确定最新名称。')
        if (history.groupby('调仓日期')['行业名称'].nunique() > 1).any():
            raise ValueError('底层信号同一行业代码在同一调仓日期映射多个名称。')
        mapping[code] = history.sort_values('调仓日期').iloc[-1]['行业名称']
    return mapping


def _inspect(book, universe, source, cache):
    label, mapping_sheet, level = UNIVERSES[universe]
    price_sheet = '附_' + label + '行业指数走势'
    meta = {'universe_id': universe, 'universe_label': label, 'available': False,
            'unavailable_reasons': [], 'warnings': [], 'industry_count': 0,
            'mapping_count': 0, 'mapped_price_count': 0, 'mapping_complete': False,
            'unmapped_price_codes': [], 'mapping_without_prices': [], 'wrong_level_price_codes': [],
            'price_industries': [], 'industry_names': {}, 'industries': [],
            'price_availability': {}, 'coverage': {'prices': [None, None], 'nav': [None, None]},
            'benchmark_available': False,
            'builtin_factors_available': False, 'user_factors_required': True,
            'source': {**source, 'price_sheet': price_sheet, 'mapping_sheet': mapping_sheet,
                       'nav_sheet': '策略净值', 'universe_id': universe}}
    prices = None
    nav = pd.DataFrame(index=pd.DatetimeIndex([], name='date'), columns=['中证800R'], dtype=float)
    mappings = {}
    other_codes = set()
    try:
        if universe == 'sw_l1':
            price_sheet = resolve_sw1_price_sheet(book.sheet_names)
            meta['source']['price_sheet'] = price_sheet
        prices = _date_index(_read(book, price_sheet, cache), price_sheet)
        if not all(isinstance(c, str) and c.strip() == c and c and not c.startswith('Unnamed:') for c in prices):
            raise ValueError(price_sheet + '行情代码列名缺失或无效。')
        prices = _numeric(prices, price_sheet)
        meta.update(industry_count=len(prices.columns), price_industries=list(prices.columns))
        meta['coverage']['prices'] = _coverage(prices)
        meta['price_availability'] = {
            c: {'first': _date(prices[c].first_valid_index()), 'last': _date(prices[c].last_valid_index()),
                'valid_rows': int(prices[c].notna().sum()), 'missing_rows': int(prices[c].isna().sum())}
            for c in prices}
        if mapping_sheet in book.sheet_names:
            mapping = _read(book, mapping_sheet, cache)
            mappings = _mapping(mapping, level + '行业代码', level + '行业', mapping_sheet)
            for other_level in ['一级', '二级', '三级']:
                column = other_level + '行业代码'
                if other_level != level and column in mapping:
                    other_codes.update(mapping[column].dropna())
        elif universe == 'sw_l1' and '底层信号' in book.sheet_names:
            # Old model workbooks predate the hierarchy tables. Use recorded
            # identities only; the remaining price-only columns stay unnamed.
            mapping_sheet = '底层信号'
            meta['source']['mapping_sheet'] = mapping_sheet
            mappings = _signal_mapping(_read(book, mapping_sheet, cache))
        else:
            raise ValueError('工作簿缺少行业映射表：' + mapping_sheet)
        # A code known to another classification is evidence of mislabelling,
        # even if its spelling looks plausible. Never infer from prefixes.
        unmapped = sorted(set(prices) - set(mappings))
        for foreign_sheet in ({spec[1] for spec in UNIVERSES.values()} - {mapping_sheet}) if unmapped else []:
            if foreign_sheet in book.sheet_names:
                try:
                    foreign = _read(book, foreign_sheet, cache)
                except (ValueError, TypeError, KeyError) as exc:
                    meta['warnings'].append('其他体系映射无法读取，未映射代码的跨体系核验未完成：' + str(exc))
                    continue
                for column in ['一级行业代码', '二级行业代码', '三级行业代码']:
                    if column in foreign:
                        other_codes.update(foreign[column].dropna())
        wrong_level = sorted(set(unmapped) & other_codes)
        names = {c: mappings[c] for c in prices if c in mappings}
        meta.update(mapping_count=len(mappings), mapped_price_count=len(names),
                    mapping_complete=not unmapped, unmapped_price_codes=unmapped,
                    mapping_without_prices=sorted(set(mappings) - set(prices)),
                    wrong_level_price_codes=wrong_level, industry_names=names,
                    industries=[{'行业代码': c, '行业名称': names.get(c)} for c in prices])
        if wrong_level:
            meta['unavailable_reasons'].append(
                price_sheet + '包含映射表中其他层级或体系的代码，不能视为' + label + '行情：' + ', '.join(wrong_level))
        if not names:
            meta['unavailable_reasons'].append('行情代码与' + label + '映射没有交集。')
        if unmapped:
            meta['warnings'].append('以下行情缺少本层级名称映射，仅保留原始代码，不猜测名称：' + ', '.join(unmapped))
        empty_codes = [c for c in prices if not prices[c].notna().any()]
        if empty_codes:
            meta['warnings'].append('以下行业行情整列缺失，不能作为候选：' + ', '.join(empty_codes))
        try:
            raw_nav = _read(book, '策略净值', cache)
            if '中证800R' not in raw_nav:
                raise ValueError('策略净值缺少中证800R基准。')
            candidate_nav = _numeric(_date_index(raw_nav.iloc[:, [0, raw_nav.columns.get_loc('中证800R')]], '策略净值'), '中证800R')
            meta['coverage']['nav'] = _coverage(candidate_nav)
            meta['benchmark_availability'] = {
                'first': _date(candidate_nav['中证800R'].first_valid_index()), 'last': _date(candidate_nav['中证800R'].last_valid_index()),
                'missing_rows': int(candidate_nav['中证800R'].isna().sum())}
            if not candidate_nav['中证800R'].notna().any():
                raise ValueError('中证800R基准没有有效行情。')
            if not set(candidate_nav.dropna().index).intersection(prices.index):
                raise ValueError('行业行情与中证800R基准没有共同有效日期。')
            nav = candidate_nav
            meta['benchmark_available'] = True
        except (ValueError, TypeError, KeyError) as exc:
            meta['benchmark_unavailable_reason'] = str(exc)
            meta['warnings'].append('中证800R及相对该基准的超额不可计算，仍可计算绝对收益及行业等权比较：' + str(exc))
    except (ValueError, TypeError, KeyError) as exc:
        meta['unavailable_reasons'].append(str(exc))
    meta['available'] = not meta['unavailable_reasons']
    meta['supports'] = {'views': False, 'history': False, 'model_explanation': False,
                        'stored_strategy_nav': False, 'builtin_factor_backtests': False,
                        'benchmark_comparisons': meta['available'] and meta['benchmark_available'],
                        'custom_backtests': meta['available'], 'user_factor_backtests': meta['available']}
    meta['limits'] = ['该数据接入仅提供行业行情、名称映射及中证800R；必须提供当前体系的用户因子后才可回测。',
                      '不生成因子，不跨体系搬用内置排名；缺失行情不前向填充。',
                      '行业映射是当前工作簿快照，未提供分类变更的历史生效日期。']
    return meta, prices, nav


def inventory(path, expected_sha256=None):
    """Return all four keyed summaries, retaining invalid/missing sheet evidence."""
    out = {}
    with _snapshot(path, expected_sha256) as (book, source):
        cache = {}
        for key in UNIVERSES:
            meta, _, _ = _inspect(book, key, source, cache)
            if key == 'sw_l1' and {'底层信号', '历史持仓', '策略净值'}.issubset(book.sheet_names):
                meta['builtin_factors_available'] = True
                meta['user_factors_required'] = False
                meta['supports']['builtin_factor_backtests'] = meta['available']
            out[key] = meta
    return out


class UniverseData:
    """Price data for user-factor portfolios, isolated to one declared universe."""

    def __init__(self, path, universe, expected_sha256=None):
        self.universe_id = normalize_universe(universe)
        self.universe_label = universe_label(self.universe_id)
        with _snapshot(path, expected_sha256) as (book, source):
            meta, self.prices, self.nav = _inspect(book, self.universe_id, source, {})
        if not meta['available']:
            raise ValueError(self.universe_label + '数据不可用于回测：' + '；'.join(meta['unavailable_reasons']))
        self._metadata = meta
        self.source = meta['source']
        self.industry_names = meta['industry_names']
        self.builtin_factors_available = False
        self.signals = pd.DataFrame(columns=['调仓日期', '行业代码', '行业名称'])
        self.rank_fields = []
        self.dates = pd.DatetimeIndex([])
        candidates = {}
        for code in self.prices:
            for alias in {code, code.rsplit('.', 1)[0], self.industry_names.get(code)} - {None}:
                candidates.setdefault(alias, set()).add(code)
        self.ambiguous_aliases = {name for name, codes in candidates.items() if len(codes) > 1}
        self.aliases = {name: next(iter(codes)) for name, codes in candidates.items() if len(codes) == 1}

    def metadata(self):
        return copy.deepcopy(self._metadata)

    def resolve(self, industry, allow_prices=True):
        if industry in self.ambiguous_aliases:
            raise ValueError('当前行业体系内名称/无后缀代码不唯一，请明确完整行业代码。')
        code = self.aliases.get(industry)
        if code is None:
            raise ValueError('行业名称/代码在' + self.universe_label + '内无精确匹配，请从metadata确认。')
        if not allow_prices:
            raise ValueError('当前行业体系没有内置排名或持仓，必须提供用户因子。')
        return code
