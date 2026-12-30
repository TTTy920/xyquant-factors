"""Write local, self-contained timing study artifacts."""

from __future__ import annotations

from html import escape
import json
import math
from pathlib import Path

import pandas as pd


LABELS = {
    "indicators": "指标明细",
    "snapshot": "观察日诊断",
    "decisions": "筛选结果",
    "candidates": "联选结果",
    "events": "事件状态与收益",
    "summary": "分组统计",
    "rejections": "事件排除统计",
}


def _text(value):
    return escape("" if value is None else str(value), quote=True)


def _price_chart(frame, heading):
    points = []
    for row in frame.tail(260).itertuples(index=False):
        value = None
        if not pd.isna(row.valid) and row.valid and not pd.isna(row.close):
            close = float(row.close)
            if math.isfinite(close):
                value = close
        points.append((pd.Timestamp(row.date).strftime("%Y-%m-%d"), value))
    values = [value for _, value in points if value is not None]
    if not values:
        return f"<h3>{_text(heading)}</h3><p>本图无有效价格。</p>"

    low, high = min(values), max(values)
    span = high - low
    shapes = []
    segment = []
    for number, (_, value) in enumerate(points):
        if value is None:
            segment = []
            continue
        if not segment:
            shapes.append(segment)
        x = 87 + 596 * number / max(1, len(points) - 1)
        y = 102 if not span else 170 - 136 * (value - low) / span
        segment.append(f"{x:.2f},{y:.2f}")
    graphics = []
    for segment in shapes:
        if len(segment) == 1:
            x, y = segment[0].split(",")
            graphics.append(f'<circle cx="{x}" cy="{y}" r="3" fill="#146b5c"/>')
        else:
            graphics.append(f'<polyline points="{" ".join(segment)}"/>')
    return f"""
    <h3>{_text(heading)}</h3>
    <svg viewBox="0 0 710 210" role="img" aria-label="{_text(heading)}">
      <path d="M87 34H683 M87 170H683" stroke="#cbdad7"/>
      <g fill="none" stroke="#146b5c" stroke-width="2">{''.join(graphics)}</g>
      <g fill="#29433e" font-size="13">
        <text x="80" y="38" text-anchor="end">{high:.6g}</text>
        <text x="80" y="174" text-anchor="end">{low:.6g}</text>
        <text x="87" y="194">{points[0][0]}</text>
        <text x="683" y="194" text-anchor="end">{points[-1][0]}</text>
      </g>
    </svg>"""


def _table(name, frame, rows):
    columns = "".join(f"<th scope='col'>{_text(key)}</th>" for key in frame.columns)
    body = "".join(
        "<tr>" + "".join(f"<td>{_text(row[key])}</td>" for key in frame.columns) + "</tr>"
        for row in rows
    )
    return f"""
    <section><h2>{_text(LABELS.get(name, name))}</h2>
      <p>预览 {len(rows)} / {len(frame)} 行 · <a href="{name}.csv">完整 CSV</a></p>
      <div class="table"><table><thead><tr>{columns}</tr></thead><tbody>{body}</tbody></table></div>
    </section>"""


def write_report(out: Path, meta, tables, charts=()):
    summaries = {}
    sections = []
    for name, frame in tables.items():
        rows = json.loads(frame.head(20).to_json(orient="records", date_format="iso", date_unit="s", double_precision=15))
        summaries[name] = {"rows": len(frame), "csv": f"{name}.csv", "columns": list(frame.columns)}
        frame.to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig", date_format="%Y-%m-%d")
        sections.append(_table(name, frame, rows))
    result = {**meta, "artifacts": {"html": "report.html", "json": "report.json", "tables": summaries}}
    (out / "report.json").write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")

    figures = "".join(_price_chart(frame, heading) for heading, frame in charts)
    notices = "".join(f"<li>{_text(note)}</li>" for note in meta["limitations"])
    pills = []
    for label, key in (("操作", "operation"), ("观察截止", "as_of"), ("截面日期", "session"), ("价格尺度", "scale"), ("状态", "status")):
        if meta.get(key) is not None:
            pills.append(f"<dt>{label}</dt><dd>{_text(meta[key])}</dd>")
    (out / "report.html").write_text(f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>个股择时观察</title><style>
body{{font:16px/1.6 system-ui,sans-serif;margin:0;background:#f1f6f4;color:#132e29}}
main{{max-width:1100px;margin:auto;padding:32px 20px}} h1{{font-size:2.2rem;margin:0}}
header,section{{background:#fff;border:1px solid #d5e5df;border-radius:12px;padding:20px;margin:0 0 18px}}
dl{{display:flex;flex-wrap:wrap;gap:.2em .65em}} dt{{font-weight:bold}} dd{{margin:0 1em 0 0}}
svg{{display:block;width:100%;max-width:750px}} a{{color:#096454}} .table{{overflow:auto}}
table{{border-collapse:collapse;font-variant-numeric:tabular-nums;width:100%;text-align:left}}
td,th{{padding:6px 12px;border-bottom:1px solid #d5e5df;white-space:nowrap}} th{{background:#edf5f1}}
</style><main><header><h1>个股择时观察</h1><dl>{''.join(pills)}</dl><ul>{notices}</ul>
<a href="report.json">运行口径与文件索引 JSON</a></header>
{f'<section><h2>收盘价格</h2><p>各图最多展示末 260 条记录，空白表示缺失。</p>{figures}</section>' if figures else ''}
{''.join(sections)}</main></html>
""", encoding="utf-8")
    return result
