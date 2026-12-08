"""Load only the MCP rows required by the unchanged allocation calculations."""
from pathlib import Path
import sys

import pandas as pd

PLUGIN = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(PLUGIN/'shared'), str(PLUGIN)]
from inline_data import Reader
from allocation import Allocation, AnalysisError, day, text_date


class SnapshotDates:
    def __init__(self, reader, item):
        self.reader, self.item, self.loaded = reader, item, None

    def __len__(self):
        return self.item['snapshot_count']

    def values(self):
        if self.loaded is None:
            result = self.reader.query(dataset='index_dates', index_code=self.item['index_code'])
            self.loaded = [day(row['date']) for row in result['rows']]
            if (len(self.loaded) != len(self) or not self.loaded
                    or self.loaded != sorted(set(self.loaded))
                    or text_date(self.loaded[0]) != self.item['first_snapshot']
                    or text_date(self.loaded[-1]) != self.item['last_snapshot']):
                raise AnalysisError('成分快照日期目录不完整', code='invalid_data')
        return self.loaded

    def __iter__(self):
        return iter(self.values())

    def __getitem__(self, position):
        if position == 0:
            return day(self.item['first_snapshot'])
        if position == -1:
            return day(self.item['last_snapshot'])
        return self.values()[position]


class QueriedAllocation(Allocation):
    def __init__(self, reader):
        self.reader = reader
        directory = reader.query(dataset='indices')
        mapping = reader.query(dataset='etf_mapping')
        super().__init__(mapping={'etfs': mapping['rows'],
            'indices': [{'index_code': row['index_code'], 'index_name': name}
                        for row in directory['rows'] for name in row['index_names']],
            'evidence_date': mapping['mapping_evidence_date']})
        self._coverage = {row['index_code']: SnapshotDates(reader, row) for row in directory['rows']}
        self._dates = None
        self._sectors = None

    def classification_dates(self):
        if self._dates is None:
            result = self.reader.query(dataset='industry_dates')
            self._dates = sorted({day(row['date']) for row in result['rows']})
            labels = pd.Series(result['sw1_values'], dtype='string').str.strip().replace({'': pd.NA, '0': pd.NA, '0.0': pd.NA})
            self._sectors = set(labels.dropna())
        return self._dates

    def validate_sector(self, sector):
        self.classification_dates()
        if not isinstance(sector, str) or sector not in self._sectors | {'未分类'}:
            raise AnalysisError('未识别的申万一级行业名称', code='sector_not_found',
                                details={'sectors': sorted(self._sectors)})

    def classification_date(self, observation, mode):
        if mode not in ('same_month', 'previous_month'):
            raise AnalysisError('分类模式须为 same_month 或 previous_month')
        period = day(observation).to_period('M') - int(mode == 'previous_month')
        return max((d for d in self.classification_dates() if d.to_period('M') == period), default=None)

    def status(self, index=None):
        coverage = self.coverage()
        result = {'index_count': len(coverage),
            'constituent_coverage': [text_date(min(v[0] for v in coverage.values())),
                                     text_date(max(v[-1] for v in coverage.values()))],
            'classification_dates': [text_date(d) for d in self.classification_dates()],
            'classification': '申万一级 sw1', 'mapping_evidence_date': self.mapping.get('evidence_date')}
        if index is not None:
            code = self.resolve(index)
            result['index'] = {'index_code': code, 'names': self.names(code),
                'snapshots': [text_date(d) for d in coverage[code]],
                'latest_formal_snapshot': text_date(max(self.usable_dates(code, 'same_month'), default=None))}
        return result

    def raw(self, code, observation, mode):
        classification = self.classification_date(observation, mode)
        if classification is None:
            raise AnalysisError('该月分类尚未提供', code='classification_missing')
        result = self.reader.query(dataset='constituents', index_code=code, date=text_date(observation))
        members = pd.DataFrame(result['rows'], columns=result['columns'])
        if members.empty:
            raise AnalysisError('该指数快照没有成分记录', code='snapshot_missing')
        if members['wind_code'].isna().any():
            raise AnalysisError('成分证券代码缺失', code='invalid_data')
        codes = sorted(set(members['wind_code'].astype(str).str.strip().str.upper()))
        labels = []
        for begin in range(0, len(codes), 1000):
            labels.extend(self.reader.query(dataset='industry', date=text_date(classification),
                                           codes=codes[begin:begin+1000])['rows'])
        self._members = members
        self._industry_input = pd.DataFrame(labels, columns=['date', 'wind_code', 'sw1'])
        self._industry = None
        return super().raw(code, observation, mode)
