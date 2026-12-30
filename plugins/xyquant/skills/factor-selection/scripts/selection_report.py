"""Offline Chinese HTML, Excel, CSV, Markdown and machine-readable metadata reports for factor-selection."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
from html import escape
import json
from pathlib import Path
import platform
import tempfile
from typing import Any
import uuid

import numpy as np
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
import pandas as pd

from selection_schema import SCHEMA_VERSION, SelectionCLIConfig

# Report layout/contract format version (decoupled from plugin product version in plugin.json).
REPORT_FORMAT_VERSION = "factor-selection-report-1.0"
REPORT_VERSION = REPORT_FORMAT_VERSION


def _plugin_version() -> str | None:
    manifest = Path(__file__).resolve().parents[3] / "plugin.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        version = data.get("version")
        return version.strip() if isinstance(version, str) and version.strip() else None
    except (OSError, ValueError, TypeError):
        return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sanitize_json(obj: Any) -> Any:
    if isinstance(obj, pd.DataFrame):
        return [_sanitize_json(r) for r in obj.reset_index().to_dict(orient="records")]
    if isinstance(obj, pd.Series):
        return _sanitize_json(obj.to_dict())
    if isinstance(obj, dict):
        return {str(k): _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    if isinstance(obj, (float, np.floating)):
        return float(obj) if np.isfinite(obj) else None
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (bool, np.bool_)):
        return bool(obj)
    if obj is None or isinstance(obj, str):
        return obj
    try:
        if pd.isna(obj):
            return None
    except (TypeError, ValueError):
        pass
    return str(obj)


def _fmt(v: Any, digits: int = 4, pct: bool = False) -> str:
    if v is None:
        return "—"
    if isinstance(v, (float, np.floating)):
        if not np.isfinite(v):
            return "—"
        return f"{v * 100:.2f}%" if pct else f"{v:.{digits}f}"
    return str(v)


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    cols: list[str] = []
    seen = set()
    for r in rows:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                cols.append(k)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})


def _matrix_to_rows(df: pd.DataFrame | None) -> list[dict[str, Any]]:
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return []
    out = []
    for idx, row in df.iterrows():
        rec: dict[str, Any] = {"factor": str(idx)}
        for col in df.columns:
            v = row[col]
            rec[str(col)] = float(v) if (isinstance(v, (int, float, np.floating)) and np.isfinite(v)) else None
        out.append(rec)
    return out


def _html_table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return '<p class="empty">暂无记录。</p>'
    th = "".join(f"<th>{escape(h)}</th>" for h in headers)
    trs = "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>" for r in rows)
    return f'<div class="table-wrap"><table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table></div>'


def _svg_bar(labels: list[str], values: list[float | None], title: str, color: str = "#165069") -> str:
    valids = [v for v in values if v is not None and np.isfinite(v)]
    if not labels or not valids:
        return f'<div class="chart-box"><h3>{escape(title)}</h3><p class="empty">暂无有效对比数值。</p></div>'
    low = min(0.0, min(valids))
    high = max(0.0, max(valids))
    if high == low:
        high += 0.05
        low -= 0.05
    spread = high - low
    y0 = 225.0 - 170.0 * (0.0 - low) / spread
    grid = [f'<line x1="65" y1="{y0:.1f}" x2="845" y2="{y0:.1f}" stroke="#64748b" stroke-width="1.2"/>']
    for step in range(5):
        v = low + spread * step / 4.0
        y = 225.0 - 170.0 * (v - low) / spread
        grid.append(f'<line x1="65" y1="{y:.1f}" x2="845" y2="{y:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        grid.append(f'<text x="59" y="{y + 4:.1f}" text-anchor="end" fill="#64748b" font-size="11">{v:.3f}</text>')
    slot = 780.0 / max(1, len(labels))
    bw = min(56.0, slot * 0.55)
    bars = []
    for i, (lbl, v) in enumerate(zip(labels, values)):
        cx = 65.0 + i * slot + slot / 2.0
        if v is not None and np.isfinite(v):
            yv = 225.0 - 170.0 * (v - low) / spread
            yt = min(y0, yv)
            h = max(1.0, abs(yv - y0))
            bars.append(f'<rect x="{cx - bw / 2:.1f}" y="{yt:.1f}" width="{bw:.1f}" height="{h:.1f}" fill="{color}" rx="3"/>')
        bars.append(f'<text x="{cx:.1f}" y="248" text-anchor="middle" fill="#334155" font-size="11">{escape(lbl[:18])}</text>')
    return f'<div class="chart-box"><h3>{escape(title)}</h3><svg viewBox="0 0 875 266" role="img" aria-label="{escape(title)}">{"".join(grid + bars)}</svg></div>'


def _write_excel(path: Path, sheets: list[tuple[str, list[dict[str, Any]]]]) -> None:
    wb = openpyxl.Workbook()
    header_font = Font(name="Arial", bold=True, size=10, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="183A54")
    body_font = Font(name="Arial", size=10, color="1E293B")
    for idx, (title, rows) in enumerate(sheets):
        ws = wb.active if idx == 0 else wb.create_sheet(title)
        ws.title = title
        if not rows:
            ws.append(["info"])
            ws.append(["暂无数据"])
        else:
            cols: list[str] = []
            seen = set()
            for r in rows:
                for k in r.keys():
                    if k not in seen:
                        seen.add(k)
                        cols.append(k)
            ws.append(cols)
            for r in rows:
                vals = []
                for c in cols:
                    v = r.get(c)
                    if isinstance(v, (list, tuple)):
                        vals.append(", ".join(str(x) for x in v))
                    elif isinstance(v, dict):
                        vals.append(json.dumps(v, ensure_ascii=False))
                    else:
                        vals.append(v)
                ws.append(vals)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = Alignment(vertical="center")
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.font = body_font
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 18
    wb.save(path)
    wb.close()


def publish_selection_reports(
    out_parent: Path,
    config: SelectionCLIConfig,
    *,
    mode: str,
    selection_result: dict[str, Any] | None = None,
    oos_result: dict[str, Any] | None = None,
    downstream_rules: dict[str, Any] | None = None,
    rolling_result: dict[str, Any] | None = None,
    run_id: str | None = None,
) -> Path:
    """Atomically publish offline HTML, Excel, CSV, Markdown, frozen_spec, downstream_rules and metadata.json."""
    out_parent.mkdir(parents=True, exist_ok=True)
    task_id = run_id or str(uuid.uuid4())
    target_dir = out_parent / task_id

    spec = (selection_result or {}).get("frozen_spec") or (downstream_rules or {}).get("frozen_spec") or {}
    audit_rows = (selection_result or {}).get("candidate_audit") or []
    cs_rows = _matrix_to_rows((selection_result or {}).get("cs_corr_matrix"))
    ret_rows = _matrix_to_rows((selection_result or {}).get("ret_corr_matrix"))
    inc_rows = (selection_result or {}).get("incremental_log") or []
    oos_comp = (oos_result or {}).get("comparison_table") or []
    per_f_oos = (oos_result or {}).get("per_factor_oos") or []
    cov_log = (oos_result or {}).get("coverage_log") or []
    win_summary = (rolling_result or {}).get("window_summary") or []
    roster_stab = (rolling_result or {}).get("roster_stability") or []

    warnings = list((selection_result or {}).get("warnings") or [])
    warnings.extend((oos_result or {}).get("warnings") or [])
    warnings.extend((rolling_result or {}).get("warnings") or [])
    limitations = (downstream_rules or {}).get("feature_transform_limitations") or [
        "拟合与筛选阶段物理截断至 selection_as_of，禁止读入独立测试期数据计算任何统计。",
        "无结果或空入选时不自动放宽门槛；样本外评估结果按实测披露，不隐藏差表现。",
    ]

    overall_status = (
        (rolling_result or {}).get("status")
        if mode == "rolling"
        else (oos_result or {}).get("status") or (selection_result or {}).get("status") or "no_result"
    )

    # HTML tables & charts
    audit_html = _html_table(
        ["因子", "类别", "方向", "状态", "淘汰阶段", "淘汰原因", "排名", "得分", "训练有效期", "训练RankIC", "训练ICIR", "冗余对象", "增量残差IC"],
        [
            [
                r.get("factor_name", ""), r.get("category", ""), str(r.get("direction", "")), r.get("status", ""),
                r.get("elimination_stage", ""), r.get("elimination_reason", ""),
                _fmt(r.get("rank_order"), 0), _fmt(r.get("score"), 3),
                str(r.get("train_valid_periods", 0)), _fmt(r.get("train_mean_rank_ic")),
                _fmt(r.get("train_rank_icir")), r.get("redundant_with", ""), _fmt(r.get("resid_rank_ic")),
            ]
            for r in audit_rows
        ],
    )
    oos_html = _html_table(
        ["策略/基线", "组合状态", "有效期", "样本外RankIC", "样本外ICIR", "胜率", "多头费后累计", "多空费后累计", "NW t-stat"],
        [
            [
                r.get("portfolio", r.get("strategy", "")), r.get("portfolio_status", ""), str(r.get("valid_periods", 0)),
                _fmt(r.get("mean_rank_ic")), _fmt(r.get("rank_icir")),
                _fmt(r.get("rank_positive_ratio", r.get("positive_ratio")), pct=True),
                _fmt(r.get("long_net_total_return"), pct=True), _fmt(r.get("ls_net_total_return"), pct=True),
                _fmt(r.get("nw_tstat"), 2),
            ]
            for r in oos_comp
        ],
    )
    oos_bar_svg = _svg_bar(
        [str(r.get("portfolio", r.get("strategy", ""))) for r in oos_comp],
        [r.get("mean_rank_ic") for r in oos_comp],
        "样本外策略与基线对照（Mean RankIC）",
    )
    rolling_html = _html_table(
        ["窗口", "训练起", "训练止", "测试起", "测试止", "入选数", "入选因子", "OOS状态", "OOS RankIC", "OOS多空费后"],
        [
            [
                str(r.get("window_id", "")), r.get("train_start", ""), r.get("train_end", ""),
                r.get("test_start", ""), r.get("test_end", ""), str(r.get("n_selected", 0)),
                r.get("selected_factors", ""), r.get("oos_status", ""),
                _fmt(r.get("oos_mean_rank_ic")), _fmt(r.get("oos_ls_net_return"), pct=True),
            ]
            for r in win_summary
        ],
    )
    roster_html = _html_table(
        ["因子", "入选窗口数", "总窗口数", "入选频率"],
        [[r["factor_name"], str(r["selected_windows"]), str(r["total_windows"]), _fmt(r["selection_frequency"], pct=True)] for r in roster_stab],
    )

    corr_headers = ["因子"] + [str(c) for c in (list(cs_rows[0].keys())[1:] if cs_rows else [])]
    cs_corr_html = _html_table(
        corr_headers,
        [[r["factor"]] + [_fmt(r.get(c), 2) for c in corr_headers[1:]] for r in cs_rows],
    )

    warn_li = "".join(f"<li>{escape(str(w))}</li>" for w in warnings + limitations)
    train_range_txt = " 至 ".join(spec.get("train_range") or []) if spec.get("train_range") else "—"
    eval_range_txt = " 至 ".join((oos_result or {}).get("eval_range") or []) if (oos_result or {}).get("eval_range") else "—"

    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>因子筛选与样本外评估报告 (factor-selection)</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px; line-height: 1.55; }}
  .container {{ max-width: 1140px; margin: 0 auto; }}
  h1 {{ font-size: 24px; color: #0f172a; margin: 0 0 10px; }}
  h2 {{ font-size: 18px; color: #0f172a; margin: 26px 0 10px; border-left: 4px solid #165069; padding-left: 10px; }}
  .meta-bar {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin: 14px 0 22px; }}
  .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 14px; }}
  .card .k {{ font-size: 12px; color: #64748b; }}
  .card .v {{ font-size: 14px; font-weight: 600; color: #0f172a; margin-top: 4px; word-break: break-all; }}
  .chart-box {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; padding: 16px; margin-bottom: 16px; }}
  svg {{ width: 100%; height: auto; display: block; }}
  .table-wrap {{ overflow-x: auto; background: #fff; border: 1px solid #e2e8f0; border-radius: 8px; margin-bottom: 16px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  th {{ background: #183a54; color: #fff; text-align: left; padding: 8px 10px; white-space: nowrap; }}
  td {{ border-top: 1px solid #e2e8f0; padding: 7px 10px; white-space: nowrap; }}
  tr:nth-child(even) td {{ background: #f8fafc; }}
  .warn-box {{ background: #fffbeb; border: 1px solid #fcd34d; border-radius: 8px; padding: 14px 18px; }}
  .empty {{ color: #64748b; font-size: 13px; }}
</style>
</head>
<body>
<div class="container">
  <h1>因子筛选与独立样本外评估报告（factor-selection）</h1>
  <div class="meta-bar">
    <div class="card"><div class="k">运行模式 / 状态</div><div class="v">{escape(mode)} · {escape(str(overall_status))}</div></div>
    <div class="card"><div class="k">训练区间 / 筛选截止 (as_of)</div><div class="v">{escape(train_range_txt)} (as_of: {escape(str(spec.get('selection_as_of') or '—'))})</div></div>
    <div class="card"><div class="k">独立样本外区间</div><div class="v">{escape(eval_range_txt)}</div></div>
    <div class="card"><div class="k">入选 / 候选总数</div><div class="v">{len(spec.get('selected_factors') or [])} / {spec.get('n_candidates_tested', 0)}</div></div>
    <div class="card"><div class="k">冻结规范 SHA-256</div><div class="v">{escape(str(spec.get('spec_sha256') or '—')[:24])}…</div></div>
    <div class="card"><div class="k">数据版本摘要</div><div class="v">{escape(str(spec.get('data_version_digest') or '—')[:24])}…</div></div>
  </div>

  <h2>1. 全部候选因子与淘汰审计</h2>
  {audit_html}

  <h2>2. 训练集截面相关性矩阵</h2>
  {cs_corr_html}

  <h2>3. 样本外独立评估与基线对照</h2>
  {oos_bar_svg}
  {oos_html}

  <h2>4. 滚动窗口与名单稳定性（如适用）</h2>
  {rolling_html}
  {roster_html}

  <h2>5. 无结果、物理隔离与转换限制说明</h2>
  <div class="warn-box"><ul>{warn_li}</ul></div>
</div>
</body>
</html>
"""

    md_lines = [
        "# 因子筛选与独立样本外评估报告（factor-selection）",
        "",
        f"**模式：{mode}｜状态：{overall_status}**",
        "",
        f"- 训练区间：{train_range_txt}；筛选截止（selection_as_of）：{spec.get('selection_as_of') or '—'}",
        f"- 独立样本外区间：{eval_range_txt}",
        f"- 候选总数：{spec.get('n_candidates_tested', 0)}；入选因子：{', '.join(spec.get('selected_factors') or []) or '无（empty_selection）'}",
        f"- 冻结规范 SHA-256：`{spec.get('spec_sha256') or '—'}`；数据版本摘要：`{spec.get('data_version_digest') or '—'}`",
        "",
        "## 交付文件",
        "- `report.html`、`factor_selection.xlsx`、`frozen_spec.json`、`downstream_rules.json`、`metadata.json`",
        "- `candidate_audit.csv`、`cs_corr_matrix.csv`、`ret_corr_matrix.csv`、`incremental_log.csv`、`oos_comparison.csv`、`per_factor_oos.csv`、`coverage_log.csv`",
        "",
        "## 警告与限制",
    ] + [f"- {w}" for w in warnings + limitations]

    metadata = _sanitize_json({
        "schema_version": SCHEMA_VERSION,
        "run_id": task_id,
        "mode": mode,
        "status": overall_status,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "software": {
            "plugin_version": _plugin_version(),
            "report_format_version": REPORT_FORMAT_VERSION,
            "report_version": REPORT_VERSION,
            "python": platform.python_version(),
            "numpy": np.__version__,
            "pandas": pd.__version__,
            "openpyxl": openpyxl.__version__,
        },
        "backends": (selection_result or {}).get("backends") or {},
        "config": config.to_dict(),
        "frozen_spec": spec,
        "slice_meta": {
            k: v for k, v in ((selection_result or {}).get("slice_meta") or {}).items()
            if not str(k).startswith("_") and k != "calendar_dates"
        },
        "oos_summary": {
            "status": (oos_result or {}).get("status"),
            "eval_range": (oos_result or {}).get("eval_range"),
            "comparison_table": oos_comp,
        } if oos_result else None,
        "rolling_summary": (rolling_result or {}).get("stitched_oos_summary") if rolling_result else None,
        "warnings": warnings,
        "feature_transform_limitations": limitations,
    })
    json.dumps(metadata, ensure_ascii=False, allow_nan=False)

    with tempfile.TemporaryDirectory(prefix=".factor-selection-", dir=out_parent) as tmp:
        staging = Path(tmp) / "bundle"
        staging.mkdir()

        _write_csv(staging / "candidate_audit.csv", audit_rows)
        _write_csv(staging / "cs_corr_matrix.csv", cs_rows)
        _write_csv(staging / "ret_corr_matrix.csv", ret_rows)
        _write_csv(staging / "incremental_log.csv", inc_rows)
        _write_csv(staging / "oos_comparison.csv", oos_comp)
        _write_csv(staging / "per_factor_oos.csv", per_f_oos)
        _write_csv(staging / "coverage_log.csv", cov_log)
        if mode == "rolling":
            _write_csv(staging / "window_summary.csv", win_summary)
            _write_csv(staging / "roster_stability.csv", roster_stab)

        (staging / "frozen_spec.json").write_text(
            json.dumps(_sanitize_json(spec), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        (staging / "downstream_rules.json").write_text(
            json.dumps(_sanitize_json(downstream_rules or {}), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        (staging / "report.html").write_text(html_doc, encoding="utf-8")
        (staging / "report.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

        summary_rows = [{"key": k, "value": v} for k, v in (
            ("schema_version", SCHEMA_VERSION),
            ("report_format_version", REPORT_FORMAT_VERSION),
            ("plugin_version", metadata["software"].get("plugin_version")),
            ("mode", mode), ("status", overall_status),
            ("selection_as_of", spec.get("selection_as_of")),
            ("train_range", train_range_txt), ("eval_range", eval_range_txt),
            ("selected_factors", ", ".join(spec.get("selected_factors") or [])),
            ("spec_sha256", spec.get("spec_sha256")),
            ("data_version_digest", spec.get("data_version_digest")),
        )]
        _write_excel(staging / "factor_selection.xlsx", [
            ("Summary", summary_rows),
            ("Candidate_Audit", audit_rows),
            ("CS_Correlation", cs_rows),
            ("Ret_Correlation", ret_rows),
            ("Incremental_Log", inc_rows),
            ("OOS_Comparison", oos_comp),
            ("Per_Factor_OOS", per_f_oos),
            ("Coverage_Log", cov_log),
            ("Rolling_Windows", win_summary),
            ("Roster_Stability", roster_stab),
        ])

        artifacts = {f.name: _sha256_bytes(f.read_bytes()) for f in sorted(staging.iterdir()) if f.is_file()}
        metadata["artifacts"] = artifacts
        (staging / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        if target_dir.exists():
            raise FileExistsError(f"输出目录已存在: {target_dir}")
        staging.rename(target_dir)

    return target_dir
