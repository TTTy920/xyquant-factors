"""完整回测入口。只发布已验证的 Excel 和自包含 HTML。"""
from pathlib import Path
from datetime import datetime
from tempfile import TemporaryDirectory
import json
import os
import subprocess
import sys
sys.dont_write_bytecode = True
from dashboard import build


def export_python(book, sheets):
    """在不含 Codex Node 运行时的服务器上写出同一份三表结果。"""
    import xlsxwriter
    with xlsxwriter.Workbook(str(book), {"in_memory": True}) as wb:
        date = wb.add_format({"num_format": "yyyy-mm-dd"})
        formats = {f: wb.add_format({"num_format": f}) for f in ("0.000000", "0.00%", "0.00")}
        for name, rows in sheets.items():
            ws = wb.add_worksheet(name)
            ws.set_column(0, 2, 22)
            ws.write_row(0, 0, rows[0])
            for i, (label, a, b) in enumerate(rows[1:], 1):
                if name == "净值":
                    ws.write_datetime(i, 0, datetime.fromisoformat(label), date)
                    fmt = "0.000000"
                else:
                    ws.write(i, 0, label)
                    pct = name == "分年度收益" or label in ("年化收益率", "年化波动率", "最大回撤")
                    fmt = "0.00%" if pct else "0.00"
                ws.write_row(i, 1, [a, b], formats[fmt])


def publish(out, sheets, inputs):
    runtime = Path.home()/".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin"
    node = runtime / ("node.exe" if os.name == "nt" else "node")
    exporter = Path(__file__).resolve().with_name("export.mjs")
    payload = json.dumps(sheets, ensure_ascii=False, allow_nan=False).encode("utf-8")
    out = Path(out).resolve()
    if out.is_dir() and any(out.iterdir()):
        out = out / ("股债性价比2.0结果_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    out.parent.mkdir(parents=True, exist_ok=True)
    # 在同一磁盘临时目录导出。导出库附带的检查文件随临时目录清理。
    with TemporaryDirectory(prefix=".value-v2-", dir=out.parent) as temp:
        stage = Path(temp)
        book = stage / "股债性价比2.0回测结果.xlsx"
        if node.is_file() and os.environ.get("XYQUANT_EXCEL_ENGINE") != "python":
            subprocess.run([str(node),str(exporter),str(stage)], input=payload,
                           check=True, stdout=subprocess.DEVNULL)
        else:
            export_python(book, sheets)
        page = build(stage, inputs)
        deliver = stage / "final"
        deliver.mkdir()
        for item in (book, page):
            if not item.stat().st_size:
                raise ValueError(f"文件为空 {item.name}")
            item.replace(deliver / item.name)
        if not out.exists():
            deliver.rename(out)
        else:
            if any(out.iterdir()):
                raise FileExistsError(f"输出目录已被占用 {out}")
            for item in (book, page):
                (deliver / item.name).rename(out / item.name)
    for item in (book, page):
        print(out / item.name)
    return out


if __name__ == "__main__":
    from run import main
    main()
