"""UTF-8 audit tables and offline, bounded previews."""
from __future__ import annotations

import csv
from html import escape
from itertools import islice
import json
from math import isfinite
import tempfile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from shared.candidate_audit import render_candidate_audit

CANDIDATES = ["date", "stock_code", "selected", "score", "rank", "reason"]
AUDIT = CANDIDATES + ["distance", "coverage", "shortlisted", "condition_result", "effective_features",
                      "matched_weight_sum", "eligible_weight_sum", "distance_weight_divisor", "cutoff_k"]
DETAIL = ["date", "stock_code", "factor", "role", "target_value", "stock_value", "raw_difference", "target_scaled",
          "stock_scaled", "scaled_difference", "contribution", "effective_weight", "status", "conditions", "comparison_bounds"]
DATES = ["date", "status", "pool_count", "fit_count", "shortlist_count", "selected_count", "pool_source_date", "withheld_factor_rows", "tied_at_cutoff"]
NUMBERS = (set(DETAIL[4:12]) | set(DATES[2:6]) | {"withheld_factor_rows", "selected", "shortlisted", "score", "rank",
                                                   "distance", "coverage", "matched_weight_sum", "eligible_weight_sum",
                                                   "distance_weight_divisor"})
NOTICE = "相似度分数不是上涨概率、预期收益或投资建议。财务因子使用来源原值；比率改善不等同于现金流金额增加。"
OBSERVATIONAL = "观测日重建：没有证明数据的原始发布时间或修订历史，不可作为严格时点回测或交易信号。"
PRIVATE = "私有本地结果：含入选标的，禁止上传、公开或自动发送。非入选成员代码不导出。"


def writer(stream, fields):
    obj = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
    obj.writeheader()
    return obj


def cleaned(row):
    return {k: None if isinstance(v, float) and not isfinite(v) else v for k, v in row.items()}


def dump(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def selected_preview(out, cap):
    with (out / "candidates.csv").open(encoding="utf-8", newline="") as stream:
        return list(islice((r for r in csv.DictReader(stream) if r["selected"] == "1"), cap))


def preview(out, file, cap):
    with (out / file).open(encoding="utf-8", newline="") as stream:
        return list(islice(csv.DictReader(stream), cap))


def selected_details(out, selected, cap):
    keys = {(r["date"], r["stock_code"]) for r in selected}
    if not keys:
        return []
    with (out / "features.csv").open(encoding="utf-8", newline="") as stream:
        return list(islice((r for r in csv.DictReader(stream) if (r["date"], r["stock_code"]) in keys), cap))


def table(headers, rows):
    th = "".join(f"<th>{escape(key)}</th>" for key in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(row.get(key, '')))}</td>" for key in headers) + "</tr>" for row in rows)
    return f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>"


def reports(out, metadata):
    private = metadata["visibility"] == "private-local"
    chosen = [] if private else selected_preview(out, 1000)
    days = preview(out, "dates.csv", 370)
    feature_preview = selected_details(out, chosen, 12000)
    notices = [NOTICE]
    if not metadata["availability"]["allows_historical_chain"]:
        notices.append(OBSERVATIONAL)
    if metadata.get("no_result_reason"):
        notices.append("全期无可评估候选；保留日期轴及缺失原因。" if metadata["no_result_reason"] == "no_evaluable_pool"
                       else "全期无入选候选；按日展示筛选和缺失计数。")
    if private:
        notices.append(PRIVATE)
    target = "已隐藏" if private else metadata["target_code"]
    overview = [f'目标 {target} · {metadata["mode"]} · {metadata["rules"]["method"]}',
                f'{len(days)} 个观察日；共 {metadata["selected_count"]} 个入选键。',
                "私有池的逐股明细只保留在本地 CSV，不在报告预览展示。" if private else
                "HTML 展示前 200 个入选键及其前 500 条特征明细；完整审计以 CSV/JSON 为准。"]
    embolden = "".join(f"<p><strong>{escape(n)}</strong></p>" for n in notices)
    html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>股票相似度</title>'
            '<style>body{font:16px system-ui;margin:2rem;color:#18263a}table{border-collapse:collapse;font-size:.82rem}'
            'td,th{padding:.4rem;border:1px solid #b9c4d5}th{background:#e9eff7}section{overflow:auto}</style>'
            '<body><h1>股票相似度研究</h1>' + embolden + "".join(f"<p>{escape(s)}</p>" for s in overview)
            + '<section><h2>观察日期轴</h2>' + table(DATES, days)
            + '<h2>入选股票</h2>' + table(CANDIDATES, chosen[:200])
            + '<h2>逐特征差异及贡献</h2>' + table(DETAIL, selected_details(out, chosen[:200], 500))
            + render_candidate_audit(metadata["candidate_audit"]) + '</section></body></html>')
    with (out / "report.html").open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(html)
    wb = Workbook()
    intro = wb.active
    intro.title = "说明"
    for line in notices + overview[:2] + ["Excel 预览：前 1000 个入选键、12000 条入选明细、10000 条审计；完整结果以 CSV/JSON 为准。"]:
        intro.append([line])
    intro.column_dimensions["A"].width = 105
    for title, headers, rows in [("日期轴", DATES, days), ("入选", CANDIDATES, chosen),
                                 ("逐特征", DETAIL, feature_preview), ("候选审计", AUDIT, [] if private else preview(out, "audit.csv", 10000))]:
        ws = wb.create_sheet(title)
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2D4B72")
            ws.column_dimensions[cell.column_letter].width = min(28, max(14, len(cell.value) + 2))
        for row_idx, row in enumerate(rows, 2):
            ws.append([float(row[k]) if k in NUMBERS and row[k] else row[k] or None for k in headers])
            for cell in ws[row_idx]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
    # openpyxl serializes worksheets through temp XML even for normal workbooks.
    old_tempdir = tempfile.tempdir
    with tempfile.TemporaryDirectory(prefix="excel-work-", dir=out) as scratch:
        try:
            tempfile.tempdir = scratch
            with (out / "similarity.xlsx").open("xb") as stream:
                wb.save(stream)
        finally:
            tempfile.tempdir = old_tempdir
