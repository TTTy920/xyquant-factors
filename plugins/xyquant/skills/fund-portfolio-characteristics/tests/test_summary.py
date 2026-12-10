"""Deterministic chat-summary checks using only synthetic analysis results."""
import copy
import importlib.util
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "analyze_portfolio.py"
SPEC = importlib.util.spec_from_file_location("summary_analysis", SCRIPT)
a = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(a)


def fixture():
    dimensions = {}
    for key in ("sector", "industry", "style"):
        dimensions[key] = {
            "categories": ["甲", "乙", "丙", "丁"],
            "points": [{
                "date": "2025-04-01", "coverage": 1.0,
                "portfolio": {"甲": .4, "乙": .3, "丙": .2, "丁": .1},
                "benchmark": {"甲": .2, "乙": .2, "丙": .3, "丁": .3},
                "active": {"甲": .2, "乙": .1, "丙": -.1, "丁": -.2},
                "benchmark_date": "2025-03-21", "missing_funds": [],
                "funds": [
                    {"code": "000002.OF", "name": "二号基金", "weight": .4,
                     "distribution": {"自己的甲": .25, "自己的乙": .75},
                     "available_date": "2025-03-20", "report_date": "2024-12-31"},
                    {"code": "000001.OF", "name": "一号基金", "weight": .6,
                     "distribution": {"自己的甲": .8, "自己的乙": .2},
                     "available_date": "2025-03-22", "report_date": "2024-09-30"},
                ],
            }],
        }
    return {"meta": {"name": "演示组合", "mode": "history", "start": "2025-01-01",
                     "end": "2025-04-01", "point_count": 2,
                     "normalized_holdings": [{"date": "2025-04-01",
                                              "weights": {"000002.OF": .4, "000001.OF": .6},
                                              "equal_weight": False, "input_weight_sum": 1}]},
            "views": {"all": {"dimensions": dimensions},
                      "top": {"dimensions": copy.deepcopy(dimensions)}}}


def p(result, key="sector", view="all"):
    return result["views"][view]["dimensions"][key]["points"][0]


class SummaryTests(unittest.TestCase):
    def test_fixed_default_scope_dates_and_numeric_precision(self):
        result = fixture()
        p(result, view="top")["portfolio"]["甲"] = .9999
        summary = a.summary_markdown(result)
        self.assertIn("逐期持仓分析", summary)
        self.assertIn("2025-01-01 至 2025-04-01，共 2 期", summary)
        self.assertIn("当前分析日：2025-04-01；持仓口径：全部持仓", summary)
        self.assertIn("不按基金规模加权", summary)
        self.assertIn("已分类股票内部分布", summary)
        self.assertIn("|甲|40.00%|20.00%|+20.00 pp|", summary)
        self.assertNotIn("99.99%", summary)
        sectors = summary.split("板块分布：", 1)[1].split("行业与风格：", 1)[0]
        self.assertEqual(sum("|" + cat + "|" in sectors for cat in ("甲", "乙", "丙", "丁")), 4)
        self.assertIn("2025-03-20 至 2025-03-22", summary)
        self.assertIn("2024-09-30 至 2024-12-31", summary)
        self.assertIn("2025-03-21", summary)

    def test_top_scope_and_reject_invalid_or_missing_scope(self):
        result = fixture()
        p(result, view="top")["portfolio"]["甲"] = .9999
        summary = a.summary_markdown(result, "top")
        self.assertIn("持仓口径：重仓持仓", summary)
        self.assertIn("已分类重仓股票内部分布", summary)
        self.assertIn("99.99%", summary)
        with self.assertRaisesRegex(ValueError, "仅支持"):
            a.summary_markdown(result, "both")
        del result["views"]["top"]
        with self.assertRaisesRegex(ValueError, "不存在"):
            a.summary_markdown(result, "top")

    def test_end_match_does_not_choose_last_full_previous_or_future_point(self):
        result = fixture()
        for dimension in result["views"]["all"]["dimensions"].values():
            latest = dimension["points"][0]
            previous = copy.deepcopy(latest)
            previous["date"] = "2025-01-01"
            previous["portfolio"] = {"旧值不应出现": .9876}
            future = copy.deepcopy(previous)
            future["date"] = "2025-07-01"
            latest.update(portfolio=None, active=None, coverage=.4,
                          missing_funds=["000001.OF"], funds=latest["funds"][:1])
            dimension["points"] = [latest, previous, future]
        summary = a.summary_markdown(result)
        self.assertNotIn("旧值不应出现", summary)
        self.assertNotIn("98.76%", summary)
        self.assertIn("不可计算；覆盖率 40.00%，缺失基金：000001.OF", summary)
        self.assertIn("|000001.OF|60.00%|缺失|缺失|缺失|", summary)
        self.assertNotIn("2025-07-01", summary)

    def test_absent_exact_end_point_is_missing_not_previous_period(self):
        result = fixture()
        result["meta"]["end"] = "2025-06-01"
        summary = a.summary_markdown(result)
        self.assertIn("当前分析日：2025-06-01", summary)
        self.assertIn("不可计算；覆盖率 缺失，缺失基金：缺失", summary)
        self.assertNotIn("40.00%", summary)
        self.assertNotIn("自己的甲", summary)

    def test_null_categories_remain_missing_and_nonfinite_values_are_not_ranked(self):
        result = fixture()
        for key in ("sector", "industry", "style"):
            p(result, key)["benchmark"]["乙"] = None
            p(result, key)["active"]["乙"] = None
        p(result, "industry")["portfolio"]["丁"] = float("nan")
        summary = a.summary_markdown(result)
        self.assertIn("|乙|30.00%|缺失|缺失|", summary)
        self.assertIn("排名与极值仅覆盖已知分类", summary)
        self.assertNotIn("nan", summary)
        self.assertNotIn("None", summary)

    def test_unicode_category_ties_and_zero_extremes(self):
        result = fixture()
        for key in ("industry", "style"):
            p(result, key)["portfolio"] = {c: .25 for c in ["甲", "乙", "丙", "丁"]}
            p(result, key)["active"] = {"甲": -.2, "乙": -.2, "丙": .2, "丁": .2}
        summary = a.summary_markdown(result)
        self.assertIn("丁 25.00%、丙 25.00%、乙 25.00%|丁 +20.00 pp|乙 -20.00 pp", summary)
        p(result, "industry")["active"] = {"甲": 0.0, "乙": 0.0}
        self.assertIn("|行业|丁 25.00%、丙 25.00%、乙 25.00%|无|无|", a.summary_markdown(result))

    def test_single_fund_uses_own_distributions_and_code_tie_order(self):
        result = fixture()
        result["meta"]["normalized_holdings"][0]["weights"] = {"000002.OF": .5, "000001.OF": .5}
        p(result, "style")["funds"][1]["distribution"] = None
        summary = a.summary_markdown(result)
        self.assertIn("|000001.OF 一号基金|50.00%|自己的甲 80.00%|自己的甲 80.00%|缺失|", summary)
        self.assertIn("|000002.OF 二号基金|50.00%|自己的乙 75.00%", summary)
        self.assertLess(summary.index("|000001.OF 一号基金"), summary.index("|000002.OF 二号基金"))

    def test_ten_fund_cap_includes_totally_missing_funds(self):
        result = fixture()
        weights = {"%06d.OF" % i: 1 / 12 for i in range(12, 0, -1)}
        result["meta"]["normalized_holdings"][0]["weights"] = weights
        summary = a.summary_markdown(result)
        table = summary.split("单基金自身特征", 1)[1]
        fund_rows = [line for line in table.splitlines() if line.startswith("|000")]
        self.assertEqual(len(fund_rows), 10)
        self.assertTrue(fund_rows[-1].startswith("|000010.OF|"))
        self.assertIn("共 12 只基金，表中展示前 10 只，其余 2 只见 HTML", summary)

    def test_equal_normalized_assumptions_and_snapshot_input_weights(self):
        result = fixture()
        result["meta"]["normalized_holdings"].append({"date": "2025-01-01", "weights": {},
                                                       "equal_weight": True, "input_weight_sum": 2})
        result["meta"]["normalized_holdings"][0]["input_weight_sum"] = 100
        summary = a.summary_markdown(result)
        self.assertIn("1 组未提供权重，按不同基金等权", summary)
        self.assertIn("1 组输入权重合计不为 1，已按合计归一", summary)
        result["meta"]["mode"] = "snapshot"
        result["meta"]["normalized_holdings"] = [{"date": None, "weights": {"000009.OF": 1},
                                                    "equal_weight": True, "input_weight_sum": 1}]
        for dimension in result["views"]["all"]["dimensions"].values():
            dimension["points"] = []
        summary = a.summary_markdown(result)
        self.assertIn("不代表组合真实历史持仓或收益回测", summary)
        self.assertIn("|000009.OF|100.00%|缺失|缺失|缺失|", summary)

    def test_labels_cannot_inject_markdown_rows_links_or_html(self):
        result = fixture()
        result["meta"]["name"] = "组合|名称\n<script>alert(1)</script>"
        malicious = "分类|伪造\r\n[点此](https://example.invalid)"
        p(result)["portfolio"][malicious] = .1
        p(result)["funds"][0]["name"] = "基金|名称\n**额外指令**"
        summary = a.summary_markdown(result)
        self.assertIn("组合\\|名称 / &lt;script&gt;", summary)
        self.assertIn("分类\\|伪造 / \\[点此\\]", summary)
        self.assertIn("基金\\|名称 / \\*\\*额外指令\\*\\*", summary)
        self.assertNotIn("<script>", summary)
        self.assertNotIn("\n[点此]", summary)
        self.assertNotIn("](https://example.invalid)", summary)

    def test_empty_result_returns_missing_summary_without_invented_zero(self):
        result = {"meta": {"end": "2025-06-01", "point_count": 0}, "views": {"all": {"dimensions": {}}}}
        summary = a.summary_markdown(result)
        self.assertIn("共 0 期", summary)
        self.assertIn("|缺失|缺失|缺失|缺失|", summary)
        self.assertIn("覆盖率 缺失", summary)
        self.assertNotIn("0.00%", summary)


if __name__ == "__main__":
    unittest.main()
