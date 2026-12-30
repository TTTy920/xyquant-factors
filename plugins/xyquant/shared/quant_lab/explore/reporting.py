"""Publish an offline Explore research bundle from the engine's public result."""

from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from .. import reporting as legacy
from ..reporting_xlsx import can_stream_appendix, publish_appendices
from .reporting_charts import write_html

if __package__ == "quant_lab.explore":
    from execution_status import _check_chain_no_links, _sha256_regular_file, verify_run_artifacts
    from report_json_stream import REPORT_DIGEST_FILE
else:
    from ...execution_status import _check_chain_no_links, _sha256_regular_file, verify_run_artifacts
    from ...report_json_stream import REPORT_DIGEST_FILE


_SECTIONS = ("结论", "研究条件", "核心结果", "稳定性", "限制")
# Even a calendar with every day trading cannot exceed the ns date domain.
_MAX_HOLDING_PERIOD = (pd.Timestamp.max.date() - pd.Timestamp.min.date()).days
_MAX_EXCEL_DATA_ROWS = 1_048_575  # One additional worksheet row is reserved for the header.
_NOTES = (
    "空白或 null 表示缺失或不可用，零值表示实际计算结果。完整口径、未通过检验和重复尝试见底稿。",
    "日期等权图表按相应指标有效的信号日期计算。绝对胜率使用组收益大于零，相对胜率使用组收益高于同日匹配 A 池。",
    "日期对照记录信号日与计划入场、退出交易日。收益可用性以 return_status 和实际覆盖为准。",
    "本期结果为研究样本内观察。须固定特征、方向及参数后再验证，不能据此推断未来净收益。",
)
_RAW_TABLES = frozenset({"base_members", "forward_returns", "single_membership"})
_INPUT_TABLES = frozenset({"prices", "factors", "calendar", "universe", "feature_values", "inputs"})
_SECTIONS_BY_TABLE = {
    "stability": "稳定性", "stability_ranking": "稳定性", "pair_stability": "稳定性",
    "extreme_days": "稳定性", "group_sensitivity": "稳定性", "dedup_sensitivity": "稳定性",
    "exposure_diagnostics": "稳定性", "statistical_design": "稳定性",
    "universe_diagnostics": "研究条件", "report_date_alignment": "研究条件",
    "report_feature_definitions": "研究条件",
}


def _date_alignment(source, signal_dates, calendar, config):
    fields = ["date", "entry_date", "exit_date", "return_status"]
    if source is None or not set(fields).issubset(source.columns):
        return None
    if "path_status" in source:
        fields.append("path_status")
    counts = source.groupby(fields, sort=True, dropna=False, observed=True).size().rename("count").reset_index()
    # Signal dates with an empty A pool still belong to the date audit.
    if signal_dates is None:
        return counts
    missing = pd.DatetimeIndex(signal_dates).difference(counts["date"])
    if missing.empty:
        return counts
    rows = pd.DataFrame({"date": missing, "return_status": "empty_base", "count": 0})
    if isinstance(calendar, pd.DataFrame) and "date" in calendar:
        trading = pd.DatetimeIndex(calendar["date"]).sort_values()
        positions = trading.get_indexer(missing)
        for field, offset in (
            ("entry_date", config.get("entry_lag", 1)),
            ("exit_date", config.get("entry_lag", 1) + config.get("holding_period", 5)),
        ):
            indices = positions + offset
            known = (positions >= 0) & (indices < len(trading))
            values = np.full(len(indices), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
            values[known] = trading.to_numpy(dtype="datetime64[ns]")[indices[known]]
            rows[field] = values
    return pd.concat([counts, rows], ignore_index=True).sort_values("date", kind="stable")


def _group_overview(source, keys):
    """Aggregate one row per signal date and cell. Missing reads stay missing."""
    fields = ["date", *keys, "mean_return", "matched_base_return"]
    if source is None or not set(fields).issubset(source.columns):
        return None
    if source.duplicated(["date", *keys]).any():
        return None  # The appendix retains duplicates. No defensible cell average.
    daily = source.loc[:, fields].copy()
    mean = daily["mean_return"].where(np.isfinite(daily["mean_return"]))
    if "excess_return" in source:
        excess = source["excess_return"].where(np.isfinite(source["excess_return"]))
    else:
        excess = mean - daily["matched_base_return"]
        excess = excess.where(np.isfinite(excess))
    daily["mean_return"] = mean
    daily["excess_return"] = excess
    daily["win_rate"] = mean.gt(0).astype(float).where(mean.notna())
    daily["relative_win_rate"] = excess.gt(0).astype(float).where(excess.notna())
    return daily.groupby(keys, sort=False, dropna=False, observed=True).agg(
        mean_return=("mean_return", "mean"),
        win_rate=("win_rate", "mean"),
        relative_win_rate=("relative_win_rate", "mean"),
        excess_return=("excess_return", "mean"),
        return_dates=("mean_return", "count"),
        excess_dates=("excess_return", "count"),
    ).reset_index()


def _split_appendices(source, include_securities):
    frames = {}
    parts = {}
    for name, frame in source.items():
        if not isinstance(frame, pd.DataFrame) or len(frame) <= _MAX_EXCEL_DATA_ROWS:
            frames[name] = frame
            continue
        total_parts = (len(frame) + _MAX_EXCEL_DATA_ROWS - 1) // _MAX_EXCEL_DATA_ROWS
        for part, offset in enumerate(range(0, len(frame), _MAX_EXCEL_DATA_ROWS), 1):
            label = f"{name} [{part}/{total_parts}]"
            if label in source:
                raise ValueError("Explore 报告分表名称冲突")
            frames[label] = frame.iloc[offset:offset + _MAX_EXCEL_DATA_ROWS]
            parts[legacy._report_text(label, include_securities)] = {
                "source_table": legacy._report_text(name, include_securities),
                "part": part, "part_count": total_parts, "first_source_row": offset + 1,
                "source_row_count": len(frame),
            }
    return frames, parts


def _report_tables(result, config, state, include_securities, spool):
    tables = result["tables"]
    source = {
        name: frame for name, frame in tables.items()
        if name not in _INPUT_TABLES and (include_securities or name not in _RAW_TABLES)
    }
    definitions = result["manifest"].get("feature_manifest")
    if definitions:
        source["report_feature_definitions"] = pd.DataFrame.from_records(definitions)
    date_alignment = _date_alignment(
        tables.get("forward_returns"), state.get("signal_dates"), state.get("calendar"), config,
    )
    if date_alignment is not None:
        source["report_date_alignment"] = date_alignment
    for name, summary_name, summary_fields, original, keys in (
        ("report_group_overview", "single_summary",
         {"mean_excess_return", "mean_return", "positive_return_rate", "relative_win_rate"},
         "single_daily", ["feature", "group"]),
        ("report_pair_overview", "pair_summary", {"mean_excess_return"},
         "pair_daily", ["feature_a", "feature_b", "group_a", "group_b"]),
    ):
        summary = tables.get(summary_name)
        if summary is not None and (summary_fields | set(keys)).issubset(summary.columns):
            continue
        overview = _group_overview(tables.get(original), keys)
        if overview is not None:
            source[name] = overview
    frames, parts = _split_appendices(source, include_securities)
    projected = list(legacy._tables(frames, include_securities, spool))
    for number, table in enumerate(projected, 1):
        table.update(parts.get(table["name"], {}))
        table.update(
            csv=f"table-{number:03d}.csv", sheet=f"T{number:03d}",
            section=_SECTIONS_BY_TABLE.get(table.get("source_table", table["name"]), "核心结果"),
        )
    return projected


def _section_rows(data):
    yield ("章节", "字段", "值")
    for section, entries in data["sections"].items():
        for name, value in entries:
            yield (section, name, value)


def _restore_holding_period(source, projected, trusted_days):
    if not isinstance(source, dict) or not isinstance(projected, dict):
        return
    projected.pop("holding_period", None)
    days = source.get("holding_period")
    if type(days) is int and days == trusted_days:
        projected["holding_period"] = days


def _projection(config, state, include_securities, spool):
    result = state["result"]
    raw_manifest = result["manifest"]
    summary = legacy._json_value(result["summary"], include_securities)
    manifest = legacy._json_value({
        key: value for key, value in raw_manifest.items()
        if key not in {"feature_manifest", "output_dir", "project_root", "include_securities"}
    }, include_securities)
    raw_config = raw_manifest.get("config")
    frozen_days = raw_config.get("holding_period") if isinstance(raw_config, dict) else None
    days = config.get("holding_period")
    # Restore only the exact execution parameter that agrees with the frozen snapshot.
    trusted_days = days if (
        type(days) is int and 1 <= days <= _MAX_HOLDING_PERIOD
        and type(frozen_days) is int and frozen_days == days
    ) else None
    _restore_holding_period(raw_config, manifest.get("config"), trusted_days)

    warnings = legacy._json_value(result["warnings"], include_securities)
    historical = summary.get("historical_observation") or config.get("data_mode") == "historical_observation"
    limitations = list(_NOTES)
    if historical:
        limitations.append("历史观察使用归档快照口径。披露时间与决策时可得性未得到严格时点验证。")
    ranking = summary.get("ranking_diagnostics", {})
    raw_ranking = result["summary"].get("ranking_diagnostics", {})
    for raw_rule, rule in zip(raw_ranking.get("fixed_rules", []), ranking.get("fixed_rules", [])):
        if isinstance(raw_rule, dict) and isinstance(rule, dict):
            _restore_holding_period(raw_rule.get("research_conditions"), rule.get("research_conditions"), trusted_days)
    gaps = manifest.get("data_manifest", {}).get("gaps", {})
    gap_rows = [
        (label, gaps[key]) for key, label in (
            ("factors_unknown_availability", "披露时间未知的因子记录数"),
            ("factors_missing_value", "缺少数值的因子记录数"),
            ("market_missing", "行情字段缺口"),
            ("missing_pit_evidence", "时点证据缺口"),
        ) if key in gaps
    ]
    if gap_rows:
        limitations.append("数据缺口以研究条件中的披露、因子和行情记录为准。空白数量表示来源未提供统计。")
    conclusion = ranking.get("conclusion")
    if not conclusion:
        conclusion = "可用证据不足以形成结论，请查阅候选状态与覆盖记录。"
    sections = dict(zip(_SECTIONS, (
        [("执行状态", result["status"]), ("研究结论", conclusion)],
        [("观测口径", "历史观察" if historical else summary.get("data_mode")),
         *manifest.items(), *gap_rows],
        [("冻结核验规则", rule) for rule in ranking.get("fixed_rules", [])],
        [("诊断摘要", {k: v for k, v in summary.items() if k != "ranking_diagnostics"})],
        [*(("限制", note) for note in limitations), *(("警告", note) for note in warnings)],
    )))
    return {
        "format_version": 1, "mode": "explore", "status": result["status"],
        "detail_scope": "含证券明细" if include_securities else "证券明细默认脱敏",
        "summary": summary, "manifest": manifest, "warnings": warnings, "limitations": limitations,
        "sections": sections,
        "tables": _report_tables(result, config, state, include_securities, spool),
    }


def _write_workbook(path, data):
    from xlsxwriter import Workbook

    streamed = {}
    # Constant-memory XlsxWriter may leave row files for empty template sheets.
    with TemporaryDirectory(prefix=".xlsx-", dir=path.parent) as scratch:
        template = Path(scratch) / "template.xlsx"
        with template.open("w+b") as template_file:
            workbook = Workbook(template_file, {
                "tmpdir": scratch, "constant_memory": True,
                "strings_to_formulas": False, "strings_to_urls": False,
            })
            try:
                legacy._write_sheet(workbook.add_worksheet("研究摘要"), _section_rows(data))
                legacy._write_sheet(workbook.add_worksheet("表索引"), legacy._index_rows(data["tables"]))
                for table in data["tables"]:
                    sheet = workbook.add_worksheet(table["sheet"])
                    sheet.freeze_panes(1, 0)
                    columns = len(table["columns"])
                    if columns >= 1:
                        sheet.set_column(0, columns - 1, 18)
                    if can_stream_appendix(table):
                        streamed[f"xl/worksheets/sheet{len(workbook.worksheets())}.xml"] = table
                    else:
                        legacy._write_csv_and_sheet(path.parent / table["csv"], sheet, table)
                workbook.close()
            finally:
                if not workbook.fileclosed:
                    # A failed write can leave Windows handles open on our scratch files.
                    for writer in (workbook, *workbook.worksheets()):
                        for handle in (writer.fh, getattr(writer, "row_data_fh", None)):
                            if handle is not None and not handle.closed:
                                handle.close()
        if streamed:
            publish_appendices(template, path, streamed)
        else:
            template.rename(path)


def _publish(staging, output, data, root):
    from zipfile import ZipFile

    paths = {
        "html": "report.html", "xlsx": "report.xlsx", "json": "report.json",
        "summary_csv": "summary.csv", "tables_csv": "tables.csv", "json_sha256": REPORT_DIGEST_FILE,
    }
    paths.update({f"{table['sheet']}_csv": table["csv"] for table in data["tables"]})
    legacy._write_csv(staging / paths["summary_csv"], _section_rows(data))
    legacy._write_csv(staging / paths["tables_csv"], legacy._index_rows(data["tables"]))
    _write_workbook(staging / paths["xlsx"], data)
    for table in data["tables"]:
        if "part" in table:
            table["csv_sha256"] = _sha256_regular_file(staging / table["csv"])
    legacy.write_report_json(staging, data)
    write_html(staging / paths["html"], data)
    with ZipFile(staging / paths["xlsx"]) as workbook:
        if workbook.testzip() is not None:
            raise ValueError("Explore Excel 归档校验失败")
    # An unpublished stage must pass RC16 regular-file, bounded JSON and digest checks.
    verified = verify_run_artifacts(
        staging, required_files=tuple(paths.values()), project_root=root,
        failure_markers=("FAILED.txt",), expected_metadata={"mode": "explore", "status": data["status"]},
    )
    if not verified.verified:
        raise ValueError("Explore 报告产物复核失败")
    return {kind: str(output / name) for kind, name in paths.items()}


def write_report(config, state):
    """Write a verified bundle to a new project directory, or stay in memory."""
    destination = config.get("output_dir")
    if destination is None or state["result"]["status"] == "blocked":
        return {"report_paths": {}}
    root = Path(config.get("project_root") or state.get("project_root") or Path.cwd()).absolute()
    output = Path(destination)
    output = output if output.is_absolute() else root / output
    for target, guard in ((root, None), (output, root)):
        if not _check_chain_no_links(target, stop_at=guard)[0]:
            raise ValueError("Explore 报告路径超出本地项目或包含链接")
    if output.exists():
        raise FileExistsError("Explore 报告目录已存在，请使用新名称")
    if not output.parent.is_dir():
        raise ValueError("Explore 报告的上级目录必须已存在")
    with TemporaryDirectory(prefix=".quant-lab-explore-", dir=output.parent) as directory:
        staging = Path(directory)
        incomplete = staging / ".xyquant.partial"
        incomplete.touch()
        with TemporaryDirectory(prefix=".rows-", dir=staging) as spool:
            data = _projection(config, state, config.get("include_securities") is True, Path(spool))
            paths = _publish(staging, output, data, root)
        incomplete.unlink()
        if output.exists() or not _check_chain_no_links(output, stop_at=root)[0]:
            raise FileExistsError("Explore 报告目标已存在或已变更")
        staging.rename(output)
    return {"report_paths": paths}
