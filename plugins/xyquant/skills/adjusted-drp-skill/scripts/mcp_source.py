"""Receive authorized adjusted DRP values in memory. No workbook or credential cache."""
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request

import pandas as pd


class DrpTables:
    def __init__(self, data, counts):
        if data["schema_version"] != 1 or type(data["us_previous"]) is not bool:
            raise ValueError("股债性价比数据版本无效")
        def table(key, columns):
            rows = data[key]
            if len(rows) != counts[key] or any(len(row) != len(columns) + 1 for row in rows):
                raise ValueError("股债性价比数据不完整")
            return pd.DataFrame(rows, columns=["Date", *columns]).set_index("Date")

        fields = ["dividendyield2", "wind A"]
        if len(data["prices"][0]) == 4:
            fields.append("CBA00101.CS")
        self.prices = table("prices", fields)
        us = "美国:国债收益率:10年" + (":前一个观测值" if data["us_previous"] else "")
        self.macro = table("macro", ["中债国债到期收益率:10年", us, "中长期贷款同比"])
        self.reference = table("reference", ["改进股债性价比2.0"])


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("取数地址不接受重定向")


def fetch(job, origin):
    if (job["status"] != "ready" or job["id"] != "drp-inputs" or job["schema_version"] != 1
            or job["dataset"] != "equity_bond_valuation" or job["metric"] != "drp_inputs"
            or job["transport"] != "gzip-json" or job["calculation"] != "local"):
        raise ValueError("请使用 drp_inputs 的完整取数结果")
    version, digest, size = job["version"], job["sha256"], job["bytes"]
    if (not re.fullmatch("[0-9a-f]{64}", digest) or version != digest[:24]
            or type(size) is not int or not 0 < size <= 8 * 1024**2):
        raise ValueError("数据版本或长度无效")
    grant = job["download"]
    address = origin + "/factors/api/market-inputs/adjusted-drp/" + version + "/values.json.gz"
    if (grant["url"] != address or not grant["expires_at"] > time.time()
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,4096}", grant["ticket"])):
        raise ValueError("请重新获取当次数据读取凭据")
    request = urllib.request.Request(address, headers={"Authorization": "XYQuant-Data " + grant["ticket"]})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=60) as response:
        packed = response.read(size + 1)
    if len(packed) != size or hashlib.sha256(packed).hexdigest() != digest:
        raise ValueError("股债性价比数据校验失败")
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
        body = stream.read(32 * 1024**2 + 1)
    if len(body) > 32 * 1024**2:
        raise ValueError("股债性价比数据超出读取范围")
    return DrpTables(json.loads(body), job["counts"])


def read_mcp(mode):
    shared = Path(__file__).resolve().parents[3] / "shared"
    sys.path.insert(0, str(shared))
    try:
        from mcp_receive import MAX_JOB_BYTES, receive_job
        from xyquant_download import ORIGIN
    finally:
        sys.path.pop(0)
    if mode == "receive":
        raw = receive_job("drp-inputs", 180, lambda body: body)
    else:
        raw = sys.stdin.buffer.readline(MAX_JOB_BYTES + 1)
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_JOB_BYTES:
        raise ValueError("未收到有效的 MCP 取数结果")
    try:
        return fetch(json.loads(raw), ORIGIN)
    except urllib.error.HTTPError as exc:
        raise ValueError(f"股债性价比取数失败（HTTP {exc.code}），请重新获取授权数据。") from None
    except (OSError, KeyError, TypeError, IndexError, EOFError, ValueError):
        raise ValueError("未能加载完整历史数据，请重新查询 drp_inputs。") from None
