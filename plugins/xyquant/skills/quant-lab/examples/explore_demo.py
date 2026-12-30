"""Create a deterministic, entirely synthetic local explore example project."""

import argparse
import csv
from datetime import date, timedelta
from hashlib import sha256
import json
import math
from pathlib import Path


def _weekdays(start, end):
    while start <= end:
        if start.weekday() < 5:
            yield start.isoformat()
        start += timedelta(days=1)


def _write_tables(project):
    sessions = tuple(_weekdays(date(2024, 1, 2), date(2025, 4, 10)))
    with (project / "calendar.csv").open("x", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["date"])
        writer.writerows((day,) for day in sessions)

    with (
        (project / "prices.csv").open("x", newline="", encoding="utf-8") as prices,
        (project / "factors.csv").open("x", newline="", encoding="utf-8") as factors,
    ):
        price_rows = csv.writer(prices)
        factor_rows = csv.writer(factors)
        price_rows.writerow(["date", "stock_code", "adj_close", "listed", "amount", "volume", "turnover_rate"])
        factor_rows.writerow(["date", "stock_code", "factor", "value", "available_date"])
        for t, day in enumerate(sessions):
            for stock in range(1, 181):
                code = f"{900000 + stock:06d}.SZ"
                phase = t / (8 + stock % 17) + stock / 11
                close = 20 + stock / 50 + t * (stock % 13 - 6) / 2000 + math.sin(phase)
                volume = 11000 + 100 * stock + 2500 * math.sin(phase + stock)
                turnover = volume / (800000 + stock * 3800)
                price_rows.writerow([
                    day, code, f"{close:.8f}", "true", f"{close * volume:.4f}",
                    f"{volume:.4f}", f"{turnover:.10f}",
                ])
                if day >= "2025-01-01":
                    factor_rows.writerow([day, code, "ROE_TTM", f"{stock / 1000:.6f}", ""])
                    factor_rows.writerow([
                        day, code, "DEMO_EP_TTM", f"{((stock * 17 + t) % 181 - 50) / 1000:.6f}", "",
                    ])
                    factor_rows.writerow([
                        day, code, "DEMO_SALES_GROWTH", f"{((stock * 37 + 2 * t) % 191 - 70) / 100:.6f}", "",
                    ])


def _write_specs(project):
    synthetic_factors = ["ROE_TTM", "DEMO_EP_TTM", "DEMO_SALES_GROWTH"]
    authorization = json.dumps({"scope": "synthetic-fixtures-only", "factors": synthetic_factors}).encode()
    baseline = {
        "mode": "explore",
        "start_date": "2025-01-01",
        "end_date": "2025-03-31",
        "as_of": "2025-04-10",
        "universe": "all_listed",
        "frequency": "daily",
        "base_conditions": [{"factor": "ROE_TTM", "op": "top_pct", "value": 0.2}],
        "feature_groups": ["price_volume"],
        "features": [],
        "entry_lag": 1,
        "holding_period": 5,
        "group_count": 5,
        "data_mode": "historical_observation",
        "sources": {
            "calendar": "calendar.csv",
            "prices": "prices.csv",
            "factors": "factors.csv",
            "data_manifest": {
                "version": "synthetic-explore-v1",
                "availability_basis": "observation_date_assumed",
                "authorized_factors": synthetic_factors,
                "authorization_verified": True,
                "authorization_sha256": sha256(authorization).hexdigest(),
            },
            "factor_metadata": {
                name: {"authorized": True, "verified": True, "groups": [category],
                       "category": category, "version": "synthetic-explore-v1"}
                for name, category in (("DEMO_EP_TTM", "valuation"), ("DEMO_SALES_GROWTH", "growth"))
            },
        },
    }
    cross_category = {
        **baseline, "feature_groups": ["valuation", "growth"], "features": ["RTN_20D"],
    }
    pairs = {
        **cross_category,
        "interaction": {
            "enabled": True, "pairs": [["DEMO_EP_TTM", "DEMO_SALES_GROWTH"]], "group_count": 3,
        },
    }
    for name, spec in (
        ("explore_price_volume", baseline), ("explore_cross_category", cross_category), ("explore_pairs", pairs),
    ):
        with (project / f"{name}.json").open("x", encoding="utf-8") as stream:
            json.dump(spec, stream, indent=2, ensure_ascii=False)
            stream.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path, help="New local directory with an existing parent")
    project = parser.parse_args().project
    project.mkdir()
    _write_tables(project)
    _write_specs(project)


if __name__ == "__main__":
    main()
