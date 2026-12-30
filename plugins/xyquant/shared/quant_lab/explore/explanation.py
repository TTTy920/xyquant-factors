"""Chinese summaries and frozen, out-of-sample verification specifications."""

from copy import deepcopy
from decimal import Decimal


_DIRECTION_LABELS = {"low": "低值组", "middle": "中间分位组", "high": "高值组"}


def _candidate_text(row):
    return f"{row['feature']} 第 {row['group']} 组（{_DIRECTION_LABELS[row['direction']]}）"


def _return_text(value):
    return f"{value * 100:+.4f} 个百分点"


def _base_percentile_conditions(conditions):
    rules = []
    for condition in conditions:
        op = condition["op"]
        if op in {"top_pct", "bottom_pct"}:
            proportion = Decimal(str(condition["value"]))
            rules.append({
                "factor": condition["factor"],
                "operator": ">" if op == "top_pct" else "<=",
                "threshold": str(1 - proportion if op == "top_pct" else proportion),
            })
    return rules


def _fixed_rule(config, row, definition, base_percentile_conditions):
    keys = (
        "start_date", "end_date", "as_of", "universe", "frequency",
        "base_conditions", "base_combine", "entry_lag", "holding_period", "group_count", "data_mode",
    )
    research = {key: deepcopy(config[key]) for key in keys if key in config}
    definition_fields = ("source", "formula", "required_columns", "minimum_sessions", "version")
    group = row["group"]
    group_count = config["group_count"]
    base_text = ""
    if base_percentile_conditions:
        tests = "、".join(f"{item['factor']} {item['operator']} {item['threshold']}"
                         for item in base_percentile_conditions)
        base_text = f"A 池分位条件为 {tests}，分别用当日原候选池中相应因子有效样本的升序平均秩除以有效数。"
    return {
        "feature": row["feature"],
        "feature_definition": {key: deepcopy(definition[key]) for key in definition_fields if key in definition},
        "group": group,
        "direction": row["direction"],
        "direction_label": _DIRECTION_LABELS[row["direction"]],
        "percentile_interval": row["percentile_interval"],
        "percentile_closed": row["percentile_closed"],
        "base_percentile_conditions": deepcopy(base_percentile_conditions),
        "research_conditions": research,
        "reference": "同日 A 池内特征与收益同时有效的股票等权收益",
        "criterion": "组收益减同日匹配 A 池收益，再按日期等权汇总",
        "selection": "样本内观察后固定，按相同口径在独立时段核验",
        "validation_status": "pending_independent_validation",
        "validation_target": "预先锁定与本研究及结算窗口不重叠的时段，检验日期等权平均增量是否为正",
        "rule_text": (
            f"保持原 A 池条件、频率和收益窗口。{base_text}"
            f"每日在 A 池内按 {row['feature']} 的有限值升序排列，并列取平均秩 r，"
            "用 r 除以当日特征有限值股票数 n，分组时包含收益缺失的股票。"
            f"固定使用第 {group} 组（{_DIRECTION_LABELS[row['direction']]}），"
            f"分位区间为 ({group - 1}/{group_count}, {group}/{group_count}]，左开右闭。"
            "组收益为该组有效收益之和除以该组有效收益股票数；"
            "匹配 A 池收益为当日特征和收益同时有效的 A 池股票收益之和除以该样本数。"
            "先在同日作差，再对有差值的日期等权汇总。"
            "独立核验时保留负收益和缺口，固定特征、方向和组别。"
        ),
    }


def explain_rankings(config, improvement, stability, adverse, supported_groups, definitions):
    """Summarize observed effects and emit candidate rules with explicit provenance."""
    observed = [row for row in improvement if row["mean_excess_return"] is not None]
    positive = [row for row in observed if row["mean_excess_return"] > 0]
    negative = [row for row in adverse if row["mean_excess_return"] is not None
                and row["mean_excess_return"] < 0]
    statements = [
        f"共纳入 {len(improvement)} 个候选，其中 {len(observed)} 个有可比增量，"
        f"{len(improvement) - len(observed)} 个保留缺失或无效状态。"
    ]
    if positive:
        top = positive[0]
        statements.append(
            f"样本内平均增量最高的是{_candidate_text(top)}，"
            f"相对同日匹配 A 池为 {_return_text(top['mean_excess_return'])}"
            f"（有效 {top['observed_dates']}/{top['scheduled_dates']} 日）。"
        )
        original = top["mean_increment_vs_original_a"]
        if original is not None:
            statements.append(
                f"该组对原 A 池的同日平均增量为 {_return_text(original)}"
                f"（{top['original_base_dates']} 日）。"
            )
    elif observed:
        statements.append("当前结果未观察到正向平均收益增量。")
    else:
        statements.append("当前没有可计算的收益增量。")
    if negative:
        bottom = negative[0]
        statements.append(
            f"观察到的最不利结果是{_candidate_text(bottom)}，"
            f"相对同日匹配 A 池为 {_return_text(bottom['mean_excess_return'])}"
            f"（有效 {bottom['observed_dates']}/{bottom['scheduled_dates']} 日）。"
        )
    if stability and stability[0]["stability_rank"] is not None:
        leader = stability[0]
        statements.append(
            f"按正向月份占比及最弱月增量排序，{_candidate_text(leader)}居首，"
            f"正向月份占比 {leader['positive_month_share']:.1%}，"
            f"最弱月增量 {_return_text(leader['worst_month_excess'])}。"
        )
    if supported_groups:
        statements.append(
            f"共有 {supported_groups} 个单特征组的正向增量通过本次样本内的多重检验校正，"
            "仍需独立时段核验。"
        )
    else:
        statements.append("本样本未得到具备统计支持的可靠正向发现。")
    statements.append("各候选有效日期与覆盖可能不同，榜单仅描述样本内结果。")
    if config.get("interaction", {}).get("enabled"):
        statements.append(
            "双特征分组及行列边际均在同日两个特征同时有效的 A 池内重算。"
            "两轴各用升序平均秩除以共同池股票数，按左开右闭的三等分分位区间分组。"
            "组收益为对应交叉单元或整行、整列的有效收益等权均值，"
            "匹配 A 池收益使用该共同池的全部有效收益。"
        )
    if config.get("data_mode") == "historical_observation":
        statements.append("本次使用历史观察口径，历史时点可得性尚未由该结果证实。")

    base_percentile = _base_percentile_conditions(config.get("base_conditions", []))
    return {
        "conclusion": "".join(statements),
        "fixed_rules": [_fixed_rule(config, row, definitions[row["feature"]], base_percentile)
                        for row in positive],
        "positive_supported_groups": supported_groups,
    }
