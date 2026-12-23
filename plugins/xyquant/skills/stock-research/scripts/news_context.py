"""Filter publicly sourced notes; web search and source checks belong to the host."""
from datetime import date
import json
import re
from urllib.parse import parse_qsl, urlsplit


MAX_INPUT = 32 * 1024
SOURCE_ORDER = {"official": 2, "financial_media": 1}


def read_payload(stream):
    raw = stream.read(MAX_INPUT + 1)
    if 0 < len(raw) <= MAX_INPUT:
        try:
            value = json.loads(raw.decode("utf-8"))
            if isinstance(value, dict):
                return value
        except (ValueError, RecursionError):
            pass
    raise ValueError("上下文须为有效且不超过 32 KiB 的 UTF-8 JSON 对象")


def text(value, limit):
    return " ".join(value.split()) if isinstance(value, str) and 0 < len(value) <= limit and value.strip() else None


def article_key(link):
    if not isinstance(link, str) or not 0 < len(link) <= 2048 or re.search(r"[\s\x00-\x1f\x7f<>\\]", link):
        return None
    try:
        parsed = urlsplit(link)
        host = parsed.hostname
        if (parsed.scheme not in ("https", "http") or not host or "." not in host
                or parsed.username is not None or parsed.password is not None
                or not (parsed.path.strip("/") or parsed.query)):
            return None
        params = parse_qsl(parsed.query, keep_blank_values=True, max_num_fields=50)
        params = tuple(sorted((k, v) for k, v in params
                              if not k.casefold().startswith("utm_") and k.casefold() not in {"gclid", "fbclid"}))
        return (host.removeprefix("www."), parsed.path.rstrip("/"), params)
    except ValueError:
        return None


def event_item(row, stock):
    if not isinstance(row, dict) or row.get("stock") != stock:
        return None
    kind = row.get("source_type")
    event = row.get("event_key")
    if (not isinstance(kind, str) or kind not in SOURCE_ORDER or article_key(row.get("url")) is None
            or not isinstance(event, str) or not re.fullmatch(r"[a-z0-9][a-z0-9:_-]{0,95}", event)):
        return None
    try:
        published = date.fromisoformat(row.get("published")).isoformat()
        source_date = row.get("source_published", published)
        source_published = date.fromisoformat(source_date).isoformat()
    except (TypeError, ValueError):
        return None
    fields = {key: text(row.get(key), limit) for key, limit in (
        ("source", 90), ("title", 200), ("summary", 360), ("impact", 260), ("watch", 200))}
    if (published != row["published"] or source_date != source_published
            or source_published < published or None in fields.values()):
        return None
    return {**fields, "stock": stock, "event_key": event, "published": published,
            "source_published": source_published, "url": row["url"], "source_type": kind,
            "ongoing_basis": text(row.get("ongoing_basis"), 240),
            "material_risk": row.get("material_risk") is True}


def recent_news(payload, stock, as_of):
    def days_back(days):
        return date.fromordinal(max(1, as_of.toordinal() - days)).isoformat()

    recent_start, older_start, through = days_back(6), days_back(29), as_of.isoformat()
    result = {
        "status": "not_searched", "from": recent_start, "through": through, "company_name": None,
        "windows": {"recent": [recent_start, through], "ongoing": [older_start, days_back(7)]},
        "items": [], "coverage_note": None, "requires_risk_review": False, "used_in_factor_decision": False,
    }
    if payload is None:
        return result
    if not isinstance(payload, dict) or payload.get("stock") != stock or payload.get("as_of") != through:
        return dict(result, status="invalid_input")
    status, rows = payload.get("status"), payload.get("items")
    if (status not in ("searched", "partial", "unavailable") or not isinstance(rows, list)
            or len(rows) > 24 or (status == "unavailable" and rows)):
        return dict(result, status="invalid_input")
    result["company_name"] = text(payload.get("company_name"), 60)
    result["coverage_note"] = text(payload.get("coverage_note"), 200)
    if status == "unavailable":
        return dict(result, status=status)

    coverage = {"recent": status, "ongoing": status}
    if "window_status" in payload:
        supplied = payload["window_status"]
        if (not isinstance(supplied, dict) or set(supplied) != set(coverage)
                or any(value not in ("searched", "partial", "unavailable") for value in supplied.values())
                or (status == "searched") != all(value == "searched" for value in supplied.values())):
            return dict(result, status="invalid_input")
        coverage = dict(supplied)
    candidates = []
    for row in rows:
        item = event_item(row, stock)
        if item is None:
            status = "partial"
            coverage = {key: "partial" if value == "searched" else value for key, value in coverage.items()}
            continue
        if older_start <= item["published"] and item["source_published"] <= through:
            candidates.append(item)

    # published is the first publication date of this development, including for media copies.
    candidates.sort(key=lambda x: (x["published"], SOURCE_ORDER[x["source_type"]]), reverse=True)
    latest_by_event, used_links = {}, set()
    windows = {"recent": [], "ongoing": []}
    for item in candidates:
        key = article_key(item["url"])
        event = item["event_key"]
        if key in used_links:
            continue
        used_links.add(key)
        if event in latest_by_event:
            latest = latest_by_event[event]
            if item["published"] < recent_start <= latest["published"] and "background" not in latest:
                latest["background"] = {key: item[key] for key in ("published", "summary", "url", "source")}
            continue
        window = "recent" if item["published"] >= recent_start else "ongoing"
        item["window"] = window
        latest_by_event[event] = item
        if window == "recent" or item["ongoing_basis"]:
            windows[window].append(item)
            if coverage[window] == "unavailable":
                coverage[window] = "partial"

    for window, limit in (("recent", 3), ("ongoing", 1)):
        selected = sorted(windows[window], key=lambda x: x["material_risk"], reverse=True)[:limit]
        result["items"].extend(sorted(selected, key=lambda x: x["published"], reverse=True))
    result["requires_risk_review"] = any(item["material_risk"] for item in result["items"])
    result["window_status"] = coverage
    result["status"] = "partial" if status == "partial" else "found" if result["items"] else "no_verified_news"
    return result
