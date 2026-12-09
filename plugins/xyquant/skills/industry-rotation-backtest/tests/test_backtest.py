"""Economic invariants and input boundaries; no network or writes to source files."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from rotation_backtest import run_model


def sample():
    days = pd.bdate_range("2026-01-05", periods=10)
    prices = pd.DataFrame({"A": [100, 110, 121, 121, 121, 121, 121, 121, 121, 121],
                           "B": [100] * 10, "C": [100] * 10,
                           "801230.SI": [100] * 10}, index=days)
    rows = []
    for d in [days[0], days[3], days[6], days[9]]:
        for code, score in zip(["A", "B", "C"], [1, 2, 3]):
            rows.append({"调仓日期": d, "行业代码": code, "技术面排名": score,
                         "基本面排名": 4-score, "资金流排名": score,
                         "综合排名": score, "持仓权重": 1. if code == "A" else 0.,
                         "来源行号": len(rows)+2})
    return SimpleNamespace(prices=prices, signals=pd.DataFrame(rows),
                           nav=pd.DataFrame({"中证800R": 1., "行业轮动策略": prices["A"]/100}, index=days),
                           source={"sha256": "synthetic"}, audit=lambda: {"passed": True})


def cfg(**changes):
    c = {"mode": "custom", "start": "2026-01-05", "end": "2026-01-16",
         "factors": [{"source": "builtin", "field": "技术面排名", "direction": "lower", "weight": 1}],
         "top_n": 1, "allocation": {"method": "equal"}, "rebalance": "workbook"}
    c.update(changes)
    return c


class BacktestTests(unittest.TestCase):
    def test_original_reproduces_nav_and_close_timing(self):
        data = sample()
        result = run_model(data, {"mode": "workbook", "start": "2026-01-06", "end": "2026-01-07"})
        legacy = run_model(data, {"mode": "original", "start": "2026-01-06", "end": "2026-01-07"})
        self.assertEqual(result, legacy)
        self.assertEqual(result["model"]["mode"], "workbook")
        self.assertAlmostEqual(result["metrics"]["total_return"], .21)
        self.assertEqual(result["baseline_close"], "2026-01-05")
        self.assertLess(result["diagnostics"]["nav_max_absolute_error"], 1e-12)

    def test_original_allows_tail_warning_but_preserves_nav_check(self):
        data=sample()
        data.audit=lambda:{"passed":False,"portfolio_passed":True,"failures":["尾部名次不同"]}
        r=run_model(data,{"mode":"original","start":"2026-01-05","end":"2026-01-16"})
        self.assertFalse(r['diagnostics']['rule_audit']['passed'])
        self.assertLess(r['diagnostics']['nav_max_absolute_error'],1e-12)
        data.nav.loc['2026-01-16','行业轮动策略']=2.
        with self.assertRaisesRegex(ValueError,'净值重建'):
            run_model(data,{"mode":"original","start":"2026-01-05","end":"2026-01-16"})

    def test_80_10_10_and_direction(self):
        result = run_model(sample(), cfg(top_n=3, allocation={"method": "rank_weights", "weights": [.8,.1,.1]}))
        self.assertAlmostEqual(result["metrics"]["total_return"], .8 * .21)
        self.assertEqual([r["target_weight"] for r in result["holdings"][:3]], [.8,.1,.1])
        c = cfg(factors=[{"source": "builtin", "field": "技术面排名", "direction": "higher", "weight": 1}])
        self.assertEqual(run_model(sample(), c)["holdings"][0]["industry"], "C")

    def test_period_warmup_preserves_drift(self):
        c = cfg(top_n=2, allocation={"method":"rank_weights", "weights":[.8,.2]}, start="2026-01-07", end="2026-01-07")
        result = run_model(sample(), c)
        # After day one, A is 0.88/1.08, not still 80%.
        self.assertAlmostEqual(result["metrics"]["total_return"], .088/1.08)
        self.assertEqual(result["holdings"][0]["rebalance_date"], "2026-01-05")
        self.assertAlmostEqual(result["daily"][0]["period_nav"], 1.)

    def test_irrelevant_early_missing_does_not_block_later_period(self):
        data = sample()
        data.signals.loc[data.signals["调仓日期"] == pd.Timestamp("2026-01-05"), "技术面排名"] = np.nan
        r = run_model(data, cfg(start="2026-01-15", end="2026-01-16"))
        self.assertEqual(r["warmup_rebalance_date"], "2026-01-13")
        self.assertEqual(r["metrics"]["total_return"], 0.)

    def test_explicit_pool_and_missing_still_checked(self):
        r = run_model(sample(), cfg(industries=["B", "C"]))
        self.assertEqual(r["holdings"][0]["industry"], "B")
        with self.assertRaisesRegex(ValueError, "Excel没有"):
            run_model(sample(), cfg(industries=["UNKNOWN"]))
        with self.assertRaisesRegex(ValueError, "不重复"):
            run_model(sample(), cfg(industries=["A", "A"]))

    def test_weekly_incomplete_tail_is_not_a_rebalance(self):
        data=sample()
        data.prices=data.prices.loc[:"2026-01-14"]
        r=run_model(data,cfg(start="2026-01-09",end="2026-01-14",rebalance="weekly"))
        self.assertEqual({h["rebalance_date"] for h in r["holdings"]},{"2026-01-09"})
        self.assertEqual(r["diagnostics"]["unconfirmed_terminal_rebalance"]["last_visible_date"],"2026-01-14")

    def test_execution_after_signal_close(self):
        data = sample()
        data.signals.loc[data.signals["调仓日期"] == pd.Timestamp("2026-01-08"), "技术面排名"] = [3,1,2]
        data.prices.loc["2026-01-08":, "A"] = 242.
        data.prices.loc["2026-01-09":, "B"] = 200.
        result = run_model(data, cfg(end="2026-01-09"))
        self.assertAlmostEqual(result["metrics"]["total_return"], 3.84)

    def test_initial_and_rebalance_cost(self):
        data = sample()
        data.prices.loc[:, :] = 100.
        data.signals.loc[data.signals["调仓日期"] >= pd.Timestamp("2026-01-08"), "技术面排名"] = [3,1,2]*3
        result = run_model(data, cfg(end="2026-01-08", fee_bps=10))
        self.assertAlmostEqual(result["metrics"]["total_return"], .999*.998-1)
        self.assertAlmostEqual(result["daily"][0]["transaction_cost"], .001)
        self.assertAlmostEqual(result["daily"][-1]["transaction_cost"], .999*.002)
        self.assertTrue(all('turnover' not in row for row in result['daily']))
        self.assertGreater(result["daily"][-1]["transaction_cost"], 0)

    def test_missing_held_price_is_error(self):
        data = sample()
        data.prices.loc["2026-01-06", "A"] = np.nan
        with self.assertRaisesRegex(ValueError, "持仓行情"):
            run_model(data, cfg())

    def test_missing_factor_requires_policy(self):
        data = sample()
        data.signals.loc[data.signals["行业代码"] == "A", "技术面排名"] = np.nan
        with self.assertRaisesRegex(ValueError, "因子缺失"):
            run_model(data, cfg())
        result = run_model(data, cfg(missing_policy="drop_industry"))
        self.assertEqual(result["holdings"][0]["industry"], "B")

    def test_available_policy_reweights_only_available_inputs(self):
        data = sample()
        data.signals.loc[data.signals["行业代码"] == "A", "基本面排名"] = np.nan
        factors = [{"source":"builtin","field":f,"direction":"lower","weight":1}
                   for f in ["技术面排名","基本面排名"]]
        r = run_model(data, cfg(factors=factors, missing_policy="available"))
        self.assertEqual(r["holdings"][0]["industry"], "A")
        self.assertTrue(r["diagnostics"]["partial_factor_dates"])

    def test_future_signal_is_not_backfilled(self):
        data = sample()
        client = pd.DataFrame({"date":["2026-01-05"]*3,"available_date":["2026-01-07"]*3,
                               "industry":["A","B","C"],"factor":["x"]*3,"value":[3,2,1]})
        c = cfg(factors=[{"source":"client","field":"x","direction":"higher","weight":1}], rebalance="daily")
        with self.assertRaisesRegex(ValueError, "首个可执行信号"):
            run_model(data, c, client)
        c["start"] = "2026-01-07"
        r = run_model(data, c, client)
        self.assertEqual(r["first_signal"], "2026-01-07")
        self.assertAlmostEqual(r["metrics"]["total_return"], 0)

    def test_snapshot_missing_industry_does_not_carry_old_row(self):
        data = sample()
        client = pd.DataFrame({"date":["2026-01-05"]*3+["2026-01-08"]*2,
                               "available_date":["2026-01-05"]*3+["2026-01-08"]*2,
                               "industry":["A","B","C","B","C"],"factor":["x"]*5,"value":[9,2,1,2,1]})
        c = cfg(factors=[{"source":"client","field":"x","direction":"higher","weight":1}], rebalance="signal_dates")
        r = run_model(data,c,client)
        self.assertEqual(r["holdings"][0]["industry"], "A")
        self.assertEqual(r["holdings"][1]["industry"], "B")

    def test_mix_customer_and_builtin(self):
        client = pd.DataFrame({"date":["2026-01-05"]*3,"available_date":["2026-01-05"]*3,
                               "industry":["A","B","C"],"factor":["x"]*3,"value":[1,3,2]})
        factors=[{"source":"builtin","field":"技术面排名","direction":"lower","weight":.2},
                 {"source":"client","field":"x","direction":"higher","weight":.8}]
        r=run_model(sample(),cfg(factors=factors),client)
        self.assertEqual(r["holdings"][0]["industry"],"B")

    def test_explicit_comprehensive_client_only(self):
        client = pd.DataFrame({"date":["2026-01-05"]*2,"available_date":["2026-01-05"]*2,
                               "industry":["801230.SI","A"],"factor":["x"]*2,"value":[5,1]})
        c=cfg(factors=[{"source":"client","field":"x","direction":"higher","weight":1}])
        self.assertEqual(run_model(sample(),c,client)["holdings"][0]["industry"],"A")
        c["include_comprehensive"]=True
        self.assertEqual(run_model(sample(),c,client)["holdings"][0]["industry"],"801230.SI")

    def test_original_audit_or_reconciliation_failure_blocks(self):
        data=sample()
        data.audit=lambda:{"passed":False}
        with self.assertRaisesRegex(ValueError,"规则校验失败"):
            run_model(data,{"mode":"original","start":"2026-01-05","end":"2026-01-16"})
        data.audit=lambda:{"passed":True}
        data.nav["行业轮动策略"]=2.
        with self.assertRaisesRegex(ValueError,"净值重建"):
            run_model(data,{"mode":"original","start":"2026-01-05","end":"2026-01-16"})

    def test_direction_duplicates_weights_and_staleness(self):
        bad = cfg()
        bad["factors"][0].pop("direction")
        with self.assertRaisesRegex(ValueError, "方向"):
            run_model(sample(), bad)
        with self.assertRaisesRegex(ValueError, "合计为1"):
            run_model(sample(), cfg(top_n=2, allocation={"method":"rank_weights","weights":[.8,.3]}))
        with self.assertRaisesRegex(ValueError, "没有可用行业"):
            run_model(sample(), cfg(rebalance="daily", max_signal_age_days=0))


if __name__ == "__main__":
    unittest.main()
