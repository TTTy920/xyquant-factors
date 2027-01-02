"""Names for display only. Preserve original index identifiers in analytical data."""
import re


def index_label(selection, code):
    names = {str(c["weight_index_name"]).strip()
             for c in (selection or {}).get("components") or []
             if c.get("code") == code and c.get("weight_index_name")}
    names -= {"", code}
    if len(names) == 1:
        return f"{next(iter(names))}（{code}）"
    return f"指数（{code}，名称待核）"


def describe_issue(selection, message):
    """Read code-prefixed diagnostics from both current and earlier MCP reports."""
    if not message or not selection:
        return message
    def replace(m):
        code = m[1]
        if code not in selection.get("ratios", {}):
            return m[0]
        label = index_label(selection, code)
        if m[2]:
            return f"缺少{label}的同期成份股权重"
        return label
    # Only replace a leading identifier of a diagnostic, never a ticker in a name or formula.
    return re.sub(r"(?<![^，。；\n])([A-Z0-9_-]+\.[A-Z0-9]+)\s+(缺同期权重)?", replace, message)
