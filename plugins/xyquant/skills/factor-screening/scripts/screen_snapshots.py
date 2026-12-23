"""Consume credential-free inline query_index_allocation_data pages, never download bundles."""

from screen_engine import (
    codes,
    fields,
    integer,
    iso_date,
    label,
    require,
    normalize_code,
    is_a_share,
    private_pool,
)


def collect(pages, dataset, version, **filters):
    require(isinstance(pages, list) and 1 <= len(pages) <= 10000, "快照分页缺失或超限")
    rows = []
    for i, page in enumerate(pages):
        query = page["query"]
        total = page["total_rows"]
        limit = page["limit"]
        batch = page["rows"]
        require(
            page["dataset"] == dataset
            and page["data_version"] == version
            and page["delivery"] == "inline"
            and page["operation"] == "public_data_query"
            and isinstance(batch, list)
            and integer(limit, 1, 200)
            and integer(total, 0, 10000)
            and total == pages[0]["total_rows"]
            and limit == pages[0]["limit"]
            and page["offset"] == len(rows)
            and page["returned_rows"] == len(batch) <= limit
            and query
            == dict(dataset=dataset, data_version=version, offset=len(rows), limit=limit, **filters),
            "MCP 分页版本、查询范围、偏移或行数不一致，请重新读取",
        )
        for row in batch:
            if "date" in filters:
                require(row["date"] == filters["date"], "快照行与所选日期不符")
            if dataset == "constituents":
                require(row["index"] == filters["index_code"], "成份来源指数不符")
        rows.extend(batch)
        if i + 1 == len(pages):
            require(len(rows) == total and page["next_offset"] is None, "快照未收齐")
        else:
            require(batch and page["next_offset"] == len(rows) < total, "快照分页中断")
    return rows


def nearest(pages, dataset, version, day, **filters):
    dates = [iso_date(row["date"]) for row in collect(pages, dataset, version, **filters)]
    available = [d for d in dates if d <= day]
    require(len(set(dates)) == len(dates) and available, "快照日期重复或找不到不晚于选股日的快照")
    return str(max(available))


def from_mcp(rule, context, day, pages):
    """Retain only selected labels, codes and provenance in the customer's replay file."""
    fields(context, [], ["availability"])
    pool = rule["pool"]
    want_index = pool["type"] == "index"
    want_industry = rule.get("industry") in ("mcp-sw1", "mcp-zx1")
    required = (["indices", "index_dates", "constituents"] if want_index else []) + (
        ["industry_dates", "industry"] if want_industry else []
    )
    require(
        required and rule.get("industry") in ("mcp-sw1", "mcp-zx1", "off"),
        "MCP 快照要明确行业口径或关闭行业，不与本地表混用",
    )
    fields(pages, required)
    version = label(pages[required[0]][0]["data_version"])
    result = dict(context)
    universe = codes(pool["codes"]) if pool["type"] == "custom" else []
    if want_index:
        query = pages["indices"][0]["query"].get("query")
        options = {"query": query} if query is not None else {}
        indices = collect(pages["indices"], "indices", version, **options)
        match = [
            row for row in indices if pool["name"] == row["index_code"] or pool["name"] in row["index_names"]
        ]
        require(len(match) == 1, "请用明确的指数代码或唯一目录名称")
        index_code = label(match[0]["index_code"])
        stamp = nearest(pages["index_dates"], "index_dates", version, day, index_code=index_code)
        rows = collect(pages["constituents"], "constituents", version, date=stamp, index_code=index_code)
        universe = codes([row["wind_code"] for row in rows])
        result["index"] = dict(
            name=pool["name"], date=stamp, source="XYQuant MCP " + index_code, codes=universe
        )
    if want_industry:
        kind = rule["industry"].split("-")[1]
        stamp = nearest(pages["industry_dates"], "industry_dates", version, day)
        groups = []
        for page in pages["industry"]:
            if page["offset"] == 0:
                groups.append([])
            require(groups, "行业分页缺少首页")
            groups[-1].append(page)
        requested, seen, labels = set(), set(), {}
        require(groups, "缺少行业数据页")
        for group in groups:
            raw = group[0]["query"].get("codes")
            options = {}
            if raw == []:
                options["codes"] = []
                raw = None
            if raw is not None:
                require(
                    not private_pool(rule),
                    "自选股默认禁止上传名单，行业须用无代码筛选的授权同日完整分页，不能回退定向查询",
                )
                part = set(codes(raw))
                require(universe and not requested & part, "行业查询范围重复或不完整")
                requested.update(part)
                options["codes"] = raw
            else:
                require(len(groups) == 1, "全市场行业不能与代码分块混用")
                part = None
            rows = collect(group, "industry", version, date=stamp, **options)
            for row in rows:
                code = normalize_code(row["wind_code"])
                if part is None and not is_a_share(code):
                    continue
                require(code not in seen and (part is None or code in part), "行业股票重复或超出请求范围")
                seen.add(code)
                if row[kind] not in (None, "", "0", 0) and (not universe or code in universe):
                    labels[code] = label(row[kind])
        require(not requested or requested == set(universe), "行业查询未覆盖指定池的全部代码")
        title = "申万一级" if kind == "sw1" else "中信一级"
        result["industry"] = dict(source="XYQuant MCP " + title, date=stamp, labels=labels)
    result["mcp_version"] = version
    return result
