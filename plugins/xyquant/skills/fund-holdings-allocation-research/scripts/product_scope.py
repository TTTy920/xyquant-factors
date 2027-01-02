"""Guard industry comparisons that require look-through into other funds."""
import unicodedata


_FIELDS = ("name", "full_name", "initial_name", "requested_name", "fund_type", "category")
_NOTES = {
    "etf_feeder": "该产品为 ETF 联接基金，当前数据仅覆盖直接持有的股票，未穿透目标 ETF。",
    "fof": "该产品为基金中基金（FOF），当前数据仅覆盖直接持有的股票，未穿透所投基金。",
}
_ANALYSIS = {"compare", "changes", "history"}


def product_structure(*records):
    """Read the requested and initial shares, excluding benchmark and index names."""
    labels = [unicodedata.normalize("NFKC", "".join(str(row[key]).split())).upper()
              for row in records for key in _FIELDS if row.get(key)]
    if any("联接" in text or "ETFFEEDER" in text for text in labels):
        return "etf_feeder"
    if any(any(term in text for term in ("FOF", "基金中基金", "基金中的基金", "FUNDOFFUNDS"))
           for text in labels):
        return "fof"
    return None


def guard_report(report, *, period=None, start=None):
    """Check before loading a portfolio and again on client reassembly of saved reports."""
    identity = report.get("fund_identity") or {}
    kind = identity.get("product_structure") or product_structure(identity)
    if kind not in _NOTES:
        return report
    note = _NOTES[kind] + "直接持股的行业分布不能代表基金整体权益敞口。"
    identity = {**identity, "product_structure": kind}
    if report["action"] not in _ANALYSIS:
        return {**report, "fund_identity": identity, "scope_note": note}
    # Whitelist the envelope: old pages may contain erroneous sectors, dates, charts
    # or holding-level attribution. None of these may surface as a comparison.
    safe = {key: report[key] for key in
            ("action", "analysis_version", "data_version", "source", "view", "as_of") if key in report}
    return {**safe, "fund_identity": identity, "scope_note": note,
            "period": period or report.get("period"), "start": start or report.get("start"),
            "status": "lookthrough_required",
            "reason": note + "暂不计算行业超低配及跨期变化。可单独查询已披露的直接持股。"}


def no_direct_holdings(base, period, scope, exc):
    """No disclosed direct position does not establish zero consolidated exposure."""
    if "scope_note" not in base or exc.code != "no_holdings":
        raise exc
    return {**base, "status": exc.code, "period": period, "scope": scope,
            "reason": "未找到符合条件的直接持股记录，无法据此判断基金整体股票仓位。"}
