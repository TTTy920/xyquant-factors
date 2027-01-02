"""只读市场观察源表。服务端可在鉴权后直接调用 read_workbook()，无需传入路径。"""
import os
from io import BytesIO
from pathlib import Path
from zipfile import is_zipfile

FILENAME = "市场观察-性价比-改进股债性价比.xlsx"
SETTING = "XYQUANT_MARKET_OBSERVATION"


def locate(source=None):
    """定位明确的工作簿或挂载目录，不在其他目录搜索。"""
    configured = os.environ.get(SETTING)
    if source is None and not configured:
        raise FileNotFoundError(
            f"请用 --mcp-input stdin 或 receive 接收 XYQuant 数据，或明确提供本地工作簿路径或 {SETTING}。")
    path = Path(source or configured).expanduser()
    if path.is_dir():
        root = path.resolve()
        path = root / FILENAME
        if not path.is_file():
            hits = [f for f in root.glob("*.xlsx")
                    if f.is_file() and not f.name.startswith(("~", "."))
                    and "性价比" in f.stem and "股债" in f.stem
                    and not any(tag in f.stem for tag in ("备份", "副本", "回测结果", "收盘后才可得"))]
            if len(hits) != 1:
                raise FileNotFoundError(f"{root} 内未找到 {FILENAME}，候选工作簿 {len(hits)} 个。请用 {SETTING} 指定准确文件。")
            path = hits[0]
        if path.resolve().parent != root:
            raise ValueError("工作簿必须位于配置的数据目录内")
    if not path.is_file() or path.suffix.lower() != ".xlsx":
        raise FileNotFoundError(f"无法读取 {path}，请核对本地路径和读取权限。")
    return path


def snapshot(source=None):
    """只读取一次，避免回测过程中源文件滚动更新。"""
    path = locate(source)
    raw = path.read_bytes()
    if not is_zipfile(BytesIO(raw)):
        raise ValueError(f"{path.name} 不是可读的 XLSX，请确认源文件已完成同步")
    return path.name, raw


def read_workbook():
    """供 MCP 数据层调用。仅接受管理员配置，不接收客户端路径。"""
    return snapshot()[1]
