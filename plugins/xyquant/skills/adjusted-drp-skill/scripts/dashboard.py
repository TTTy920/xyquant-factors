"""从三表结果工作簿读取展示值。可选行情与调仓序列用于在浏览器内重跑仓位情景。"""
import json
import sys
from pathlib import Path
import pandas as pd
import numpy as np

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def build(folder, inputs=None):
    folder = Path(folder)
    book = folder / "股债性价比2.0回测结果.xlsx"
    tables = pd.read_excel(book, sheet_name=None, index_col=0)
    nav, stats, annual = [tables[s] for s in ["净值", "全样本业绩表现", "分年度收益"]]
    nav.index = pd.to_datetime(nav.index)
    dates = nav.index.strftime("%Y-%m-%d").tolist()
    if nav.shape[1] != 2 or not nav.index.is_unique or not nav.index.is_monotonic_increasing or not (nav > 0).all().all():
        raise ValueError("净值页应含日期与两列正净值，按交易日升序排列")
    if not all(nav.columns.equals(t.columns) for t in (annual,stats)):
        raise ValueError("三表策略列不一致")
    ends = nav.groupby(nav.index.year).tail(1)
    calc = (ends / ends.shift().fillna(1) - 1).loc[ends.index > nav.index[0]]
    np.testing.assert_array_equal(calc.index.year,annual.index)
    np.testing.assert_allclose(calc,annual,rtol=0,atol=1e-10)
    inputs = dict(inputs or {})
    if inputs:
        if inputs.pop("dates") != dates:
            raise ValueError("仓位情景数据与 Excel 的交易日不匹配，请使用同次回测的文件")
        scores = np.asarray(inputs["scores"], dtype=float)
        if scores.shape != (len(dates),) or not ((scores >= 0) & (scores <= 1)).all():
            raise ValueError("每日分位数缺失、越界或与净值长度不符")
        for idx, q in inputs["schedule"]:
            if idx > 0 and abs(scores[idx-1] - q) > 1e-10:
                raise ValueError("调仓记录与前一交易日分位数不一致")
    def rows(frame):
        return json.loads(frame.to_json(orient="values",double_precision=15))
    fields = ["年化收益率","年化波动率","收益风险比","最大回撤","卡玛比率","年均双边换手"]
    dataset = dict(dates=dates, nav=rows(nav), stats=rows(stats.loc[fields]),
                   annual=rows(annual.reset_index()), **inputs)
    payload = json.dumps(dataset,allow_nan=False,ensure_ascii=False,separators=(",",":")).replace("<",r"\u003c")
    library = (ASSETS/"echarts.min.js").read_text(encoding="utf-8")
    notice = "\n".join((ASSETS/f"echarts-{n}.txt").read_text(encoding="utf-8") for n in ("NOTICE","LICENSE"))
    html = (ASSETS/"dashboard.html").read_text(encoding="utf-8")
    html = html.replace("__DATA__",payload).replace("__ECHARTS__",library).replace("__NOTICE__",notice.replace("--","–"))
    dest = folder/"股债性价比2.0交互看板.html"
    dest.write_text(html,encoding="utf-8")
    return dest


if __name__ == "__main__":
    print(build(sys.argv[1]).resolve())
