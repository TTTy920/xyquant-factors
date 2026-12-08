"""Independent arithmetic and missing-data examples for the index Skill."""
import importlib.util
from pathlib import Path
import unittest
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
PATH=ROOT/'plugins/xyquant/skills/etf-index-allocation-research/scripts/allocation.py'
spec=importlib.util.spec_from_file_location('index_allocation_tests',PATH)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def engine(rows=None, labels=None, mapping=None):
    rows=rows if rows is not None else [
        ('2026-01-30','000300.SH','A',60),('2026-01-30','000300.SH','B',30),('2026-01-30','000300.SH','C',10),
        ('2026-02-27','000300.SH','A',40),('2026-02-27','000300.SH','B',25),('2026-02-27','000300.SH','D',35),
        ('2026-04-30','000300.SH','A',50),('2026-04-30','000300.SH','D',50)]
    d=pd.DataFrame(rows,columns=['date','index','wind_code','i_weight']);d['sec_name']=d['wind_code'];d['i_weight']=d['i_weight'].astype(float)
    labels=labels if labels is not None else [
        ('2026-01-31','A','电子'),('2026-01-31','B','银行'),('2026-01-31','C','银行'),
        ('2026-02-28','A','银行'),('2026-02-28','B','银行'),('2026-02-28','D','电子'),
        ('2026-04-30','A','银行'),('2026-04-30','D','电子')]
    i=pd.DataFrame(labels,columns=['date','wind_code','sw1'])
    mapping=mapping or {'etfs':[{'etf_code':'510300.OF','exchange_code':'510300.SH','etf_name':'沪深300ETF',
                               'index_code':'000300.SH','index_name':'沪深300'}],'evidence_date':None}
    return module.Allocation(members=d,industry=i,mapping=mapping)


class IndexAllocationTests(unittest.TestCase):
    def test_industry_join_and_known_concentration(self):
        s=engine().snapshot('沪深300',date='2026-01')
        self.assertEqual(s['snapshot_date'],'2026-01-30')
        self.assertEqual(s['classification_date'],'2026-01-31')
        self.assertEqual([(r['sector'],r['weight']) for r in s['industries']],[('电子',60),('银行',40)])
        self.assertEqual(s['constituent_concentration']['hhi_0_10000'],4600)
        self.assertAlmostEqual(s['constituent_concentration']['effective_count'],10000/4600)
        self.assertEqual(engine().resolve('510300.SH'),'000300.SH')

    def test_component_categories_reconcile_and_show_residual(self):
        r=engine().compare('000300.SH','2026-01','2026-02',sector='电子',top_n=1)
        c=r['requested_sector_contributions']
        self.assertEqual(c['net_change_pp'],-25)
        self.assertEqual(c['categories_pp'],{'existing_weight_change':0,'entry':35,'exit':0,'classification_change':-60})
        self.assertEqual(c['items'][0]['contribution_bp'],-6000)
        self.assertEqual(c['other_contributors_pp'],35)
        self.assertEqual(r['added_codes'],['D']);self.assertEqual(r['removed_codes'],['C'])
        bank=engine().compare('000300.SH','2026-01','2026-02',sector='银行')['requested_sector_contributions']
        self.assertEqual(bank['categories_pp'],{'existing_weight_change':-5,'entry':0,'exit':-10,'classification_change':40})
        self.assertEqual(bank['net_change_pp'],25)

    def test_history_preserves_gaps_and_explicit_end_month(self):
        h=engine().history('沪深300','电子',start='2026-01',end='2026-04')
        self.assertEqual([p['weight'] for p in h['points']],[60,35,None,50])
        self.assertEqual(h['net_change_pp'],-10)
        h=engine().history('沪深300','电子',months=3,end='2026-05')
        self.assertEqual([p['month'] for p in h['points']],['2026-03','2026-04','2026-05'])
        self.assertEqual([p['weight'] for p in h['points']],[None,50,None])

    def test_partial_weights_force_common_raw_basis(self):
        e=engine();e._members.loc[0,'i_weight']=59.95;e._members.loc[4,'i_weight']=None
        r=e.compare('沪深300','2026-01','2026-02',sector='电子')
        self.assertEqual(r['before']['weight_basis'],'raw');self.assertEqual(r['after']['weight_basis'],'raw')
        self.assertEqual(r['before']['industries'][0]['weight'],59.95)
        bank=next(r for r in r['changes'] if r['sector']=='银行')
        self.assertIsNone(bank['after_weight']);self.assertIsNone(bank['change_bp'])
        self.assertFalse(r['requested_sector_contributions']['available'])

    def test_normalization_tolerance_and_common_basis(self):
        e=engine();e._members.loc[0,'i_weight']=59.95
        r=e.compare('沪深300','2026-01','2026-02')
        self.assertEqual(r['weight_basis'],'normalized')
        self.assertAlmostEqual(r['before']['industries'][0]['weight'],59.95/99.95*100)
        self.assertAlmostEqual(sum(x['change_pp'] for x in r['changes']),0)
        e=engine();e._members.loc[0,'i_weight']=59.8
        self.assertEqual(e.snapshot('沪深300',date='2026-01')['weight_basis'],'raw')

    def test_unknown_sector_is_not_confirmed_zero(self):
        e=engine();e._industry_input=e._industry_input[e._industry_input['wind_code']!='D']
        s=e.snapshot('沪深300',date='2026-02')
        self.assertFalse(s['classification_complete'])
        self.assertIsNone(e.sector_value(s,'电子'))
        self.assertIsNone(next(r for r in s['industries'] if r['sector']=='未分类')['rank'])

    def test_explicit_missing_month_and_ambiguity_raise(self):
        with self.assertRaises(module.AnalysisError):engine().snapshot('沪深300',date='2026-03')
        e=engine();copy=e._members.copy();copy['index']='399300.SZ';e._members=pd.concat([e._members,copy])
        e.mapping['etfs'].append({'index_code':'399300.SZ','index_name':'沪深300'})
        with self.assertRaises(module.AnalysisError) as err:e.resolve('沪深300')
        self.assertEqual(err.exception.code,'ambiguous_index')
        self.assertEqual(e.resolve('000300.SH'),'000300.SH')

    def test_cross_index_requires_identical_observation_and_classification(self):
        e=engine();copy=e._members[e._members['date']!='2026-04-30'].copy();copy['index']='000905.SH'
        e._members=pd.concat([e._members,copy])
        r=e.compare_indices('000300.SH','000905.SH')
        self.assertEqual(r['base']['snapshot_date'],'2026-02-27')
        self.assertEqual(r['comparison']['snapshot_date'],'2026-02-27')
        self.assertTrue(all(x['change_bp']==0 for x in r['changes']))
        with self.assertRaises(module.AnalysisError):e.compare_indices('000300.SH','000905.SH',date='2026-04')

    def test_formal_latest_and_previous_month_mode(self):
        e=engine();row=e._members.iloc[-1:].copy();row['date']='2026-05-29';row['i_weight']=100
        e._members=pd.concat([e._members,row])
        s=e.snapshot('沪深300');self.assertEqual(s['snapshot_date'],'2026-04-30')
        self.assertEqual(s['latest_constituent_date'],'2026-05-29')
        provisional=e.snapshot('沪深300',classification_mode='previous_month')
        self.assertEqual(provisional['snapshot_date'],'2026-05-29');self.assertTrue(provisional['provisional'])
        self.assertEqual(provisional['classification_date'],'2026-04-30')
        with self.assertRaises(module.AnalysisError) as error:e.snapshot('沪深300',date='2026-05')
        self.assertEqual(error.exception.code,'classification_missing')

    def test_numeric_zero_classification_is_unclassified(self):
        e=engine();e._industry_input.loc[0,'sw1']=0
        s=e.snapshot('沪深300',date='2026-01')
        self.assertFalse(s['classification_complete'])
        self.assertEqual(next(r['weight'] for r in s['industries'] if r['sector']=='未分类'),60)

    def test_conflicting_duplicate_and_negative_weights_rejected(self):
        e=engine();duplicate=e._members.iloc[:1].copy();duplicate['i_weight']=1
        e._members=pd.concat([e._members,duplicate])
        with self.assertRaises(module.AnalysisError):e.snapshot('沪深300',date='2026-01')
        e=engine();e._members.loc[0,'i_weight']=-1
        with self.assertRaises(module.AnalysisError):e.snapshot('沪深300',date='2026-01')


if __name__=='__main__':unittest.main()
