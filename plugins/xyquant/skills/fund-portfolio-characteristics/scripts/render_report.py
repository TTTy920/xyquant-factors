"""Render a portable, offline portfolio characteristics report.

Usage: python render_report.py analysis.json output.html
"""

from __future__ import annotations

import argparse
import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path


def _json_value(value):
    """Keep JSON valid when a caller supplies dates or non-finite numeric values."""
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        return _json_value(value.item())
    return value


def render_report(result: dict, output_path: str | Path) -> Path:
    """Embed an analysis result in a self-contained HTML file and return its path."""
    if not isinstance(result, Mapping) or not isinstance(result.get("views"), Mapping):
        raise ValueError("分析结果必须包含 views 对象。")
    template_path = Path(__file__).resolve().parent.parent / "assets" / "report.html"
    template = template_path.read_text(encoding="utf-8")
    payload = json.dumps(_json_value(result), ensure_ascii=False, allow_nan=False)
    # A JSON script element still obeys the HTML parser's closing-tag rules.
    # Escape HTML delimiters so untrusted labels cannot terminate the data element.
    payload = (payload.replace("&", "\\u0026").replace("<", "\\u003c")
               .replace(">", "\\u003e").replace("\u2028", "\\u2028")
               .replace("\u2029", "\\u2029"))
    if template.count("__REPORT_DATA__") != 1:
        raise ValueError("报告模板缺少唯一的数据插入位置。")
    output_path = Path(output_path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(template.replace("__REPORT_DATA__", payload), encoding="utf-8")
    return output_path


def main():
    parser = argparse.ArgumentParser(description="生成可离线打开的基金组合特征报告")
    parser.add_argument("analysis", type=Path, help="分析结果 JSON")
    parser.add_argument("output", type=Path, help="输出 HTML")
    args = parser.parse_args()
    result = json.loads(args.analysis.read_text(encoding="utf-8-sig"))
    print(render_report(result, args.output))


if __name__ == "__main__":
    main()
