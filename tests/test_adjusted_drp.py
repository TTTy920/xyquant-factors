"""Offline checks for the numeric-only MCP input adapter."""
import gzip
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/xyquant/skills/adjusted-drp-skill/scripts"
SPEC = importlib.util.spec_from_file_location("adjusted_source", SCRIPTS / "mcp_source.py")
source = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(source)
ORIGIN = "https://localhost"


class AdjustedInputTests(unittest.TestCase):
    def setUp(self):
        self.raw = dict(schema_version=1, us_previous=True,
                        prices=[["2025-12-31", 1.23, 3210.123456, 210.34]],
                        macro=[["2025-12-30", 0, None, -1], ["2025-12-31", 1, 2, None]],
                        reference=[["2025-12-31", 0.5]])
        self.data = gzip.compress(json.dumps(self.raw).encode())
        digest = hashlib.sha256(self.data).hexdigest()
        self.job = dict(status="ready", id="drp-inputs", dataset="equity_bond_valuation",
                        metric="drp_inputs", schema_version=1, transport="gzip-json", calculation="local",
                        sha256=digest, version=digest[:24], bytes=len(self.data),
                        counts=dict(prices=1, macro=2, reference=1),
                        download=dict(ticket="fixture", expires_at=int(time.time())+120,
                                      url=ORIGIN+"/factors/api/market-inputs/adjusted-drp/"+digest[:24]+"/values.json.gz"))

    def test_columns_and_missing_observations(self):
        with patch.object(source.urllib.request, "build_opener") as open_client:
            open_client.return_value.open.return_value = io.BytesIO(self.data)
            tables = source.fetch(self.job, ORIGIN)
            request = open_client.return_value.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "XYQuant-Data fixture")
            self.assertNotIn("fixture", request.full_url)
        self.assertEqual(tables.prices.loc["2025-12-31", "wind A"], 3210.123456)
        self.assertEqual(tables.prices.loc["2025-12-31", "CBA00101.CS"], 210.34)
        self.assertEqual(tables.macro.iloc[0, 0], 0)
        self.assertTrue(tables.macro.isna().iloc[0, 1])
        self.assertIn("前一个观测值", tables.macro.columns[1])
        self.assertEqual(tables.reference.iloc[0, 0], 0.5)

    def test_boundary_and_integrity(self):
        with patch.object(source.urllib.request, "build_opener") as open_client:
            for change in [dict(expires_at=0), dict(url="https://example.invalid/values"), dict(ticket="")]:
                with self.assertRaises(ValueError):
                    source.fetch(dict(self.job, download=dict(self.job["download"], **change)), ORIGIN)
            open_client.assert_not_called()
            open_client.return_value.open.return_value = io.BytesIO(self.data[:-1] + b"x")
            with self.assertRaises(ValueError):
                source.fetch(self.job, ORIGIN)

    def test_signal_only_and_unfilled_us_source(self):
        self.raw["us_previous"] = False
        self.raw["prices"][0].pop()
        tables = source.DrpTables(self.raw, self.job["counts"])
        self.assertNotIn("CBA00101.CS", tables.prices.columns)
        self.assertNotIn("前一个观测值", tables.macro.columns[1])
