"""Cross-sectional feature groups inside the preselected A pool."""

import numpy as np
import pandas as pd


def assign_groups(values: pd.Series, dates: pd.Series, group_count: int) -> pd.DataFrame:
    """Rank finite feature values within date, independently of return availability.

    Divide ascending average ranks by the daily count of finite values.
    Group g covers ((g - 1) / group_count, g / group_count], so an exact
    cut belongs to the lower group and ties stay together.
    """
    numeric = pd.to_numeric(values, errors="raise").to_numpy(dtype=float, na_value=np.nan)
    clean = pd.Series(np.where(np.isfinite(numeric), numeric, np.nan), index=values.index)
    by_date = clean.groupby(dates, sort=False)
    n = by_date.transform("count")
    rank = by_date.rank(method="average")
    percentile = rank.div(n.where(n.gt(0)))
    # Average ranks are integers or half-integers. Double both terms
    # to perform the right-closed bucket calculation in integers.
    doubled_rank = rank.mul(2).astype("Int64")
    doubled_n = n.mul(2).where(n.gt(0), 1)
    group = (doubled_rank * group_count - 1) // doubled_n + 1
    return pd.DataFrame({
        "value": clean,
        "feature_percentile": percentile,
        "group": group,
    })
