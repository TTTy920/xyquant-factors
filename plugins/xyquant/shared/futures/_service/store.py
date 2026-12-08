"""客户侧唯一数据源：管理员挂载的已发布快照。无联网、无原研究路径。"""
import hashlib,json,os
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
_PINNED=None
class PublicError(Exception):pass

def active():
    if _PINNED is not None:return _PINNED
    root=Path(os.getenv('FUTURES_PUBLISHED_ROOT',str(ROOT/'published'))).resolve()
    if (root/'manifest.json').is_file():return root
    if not (root/'latest.json').is_file():raise PublicError('尚未发布研究数据包，请管理员上传')
    name=json.loads((root/'latest.json').read_text()).get('snapshot','')
    path=(root/name).resolve()
    if not path.is_relative_to(root) or not (path/'manifest.json').is_file():raise PublicError('发布索引无效')
    return path

def pin_active():
    global _PINNED
    _PINNED=active()
    return _PINNED

def manifest():
    p=active();d=json.loads((p/'manifest.json').read_text())
    if d.get('status')!='complete':raise PublicError('数据包尚未完整发布')
    return d

def read(relative):
    base=active();p=(base/relative).resolve()
    if not p.is_relative_to(base):raise PublicError('数据路径无效')
    files=manifest()['files'];key=p.relative_to(base).as_posix()
    if key not in files or not p.is_file():raise PublicError('该项数据未发布，请管理员补充；客户端不会取接口数据')
    if hashlib.sha256(p.read_bytes()).hexdigest()!=files[key]:raise PublicError('发布文件校验失败，请管理员重新上传完整数据包')
    return p

def json_file(relative):return json.loads(read(relative).read_text())

def select_board(date=None):
    dates=manifest().get('board_dates',[])
    if not dates:raise PublicError('合约快照尚未发布')
    day=date or max(dates)
    if day not in dates:raise PublicError('所选行情日期未发布。可用日期：'+','.join(dates))
    return json_file('market/'+day+'/board.json')
