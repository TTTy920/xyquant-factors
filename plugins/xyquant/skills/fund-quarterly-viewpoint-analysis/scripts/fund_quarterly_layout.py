"""Locate paired quarterly manager/text columns without a fixed quarter count."""
from datetime import date, datetime
from openpyxl.utils import get_column_letter

BASE_HEADERS = ['证券代码', '证券简称', '基金成立日', '投资类型(二级分类)', '基金经理', '类型']


def period(value):
    value = value.date().isoformat() if isinstance(value, datetime) else value.isoformat() if isinstance(value, date) else str(value)[:10]
    date.fromisoformat(value)
    if value[5:] not in ('03-31', '06-30', '09-30', '12-31'):
        raise ValueError('报告期须为季末日期')
    return value


def detect_layout(sheet):
    if not sheet.max_column or sheet.max_column > 512:
        raise ValueError('工作表列数无效')
    for row_number, values in enumerate(sheet.iter_rows(max_row=30, values_only=True), 1):
        if values[0] != BASE_HEADERS[0]:
            continue
        header = list(values)
        while header and header[-1] is None:
            header.pop()
        if header[:6] != BASE_HEADERS or (len(header) - 6) % 2 or len(header) <= 6:
            raise ValueError('基础字段或季度列结构不符')
        count = (len(header) - 6) // 2
        managers = [period(v) for v in header[6:6 + count]]
        texts = [period(v) for v in header[6 + count:]]
        if managers != texts or len(set(managers)) != count or managers != sorted(managers):
            raise ValueError('季度经理及文本的报告期未一一对应')
        return dict(header_row=row_number, periods=managers, count=count, text_start=6 + count,
                    width=len(header), manager_columns='G:' + get_column_letter(6 + count),
                    text_columns=get_column_letter(7 + count) + ':' + get_column_letter(len(header)))
    raise ValueError('找不到表头')
