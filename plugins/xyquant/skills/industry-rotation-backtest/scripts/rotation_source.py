"""Read one local/cloud workbook; credentials stay in environment variables."""
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
import hashlib
import json
import os
import tempfile
import zipfile

MAX_BYTES = 100 * 1024 * 1024


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if new.scheme != 'https' or new.username or new.password:
            raise ValueError('云端重定向必须保持HTTPS且不能包含明文认证信息。')
        if getattr(req, '_credential_headers', False) and (old.hostname, old.port) != (new.hostname, new.port):
            raise ValueError('带认证头的下载不能跨站重定向；请提供最终下载地址。')
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected._credential_headers = getattr(req, '_credential_headers', False)
        return redirected


def settings(source=None, config=None):
    config = config or os.environ.get('ROTATION_CONFIG')
    default_config = Path(__file__).resolve().parents[1] / 'source.json'
    if not config and default_config.is_file():
        config = default_config
    values = {}
    base = Path.cwd()
    if config:
        p = Path(config).expanduser().resolve()
        values = json.loads(p.read_text(encoding='utf-8-sig'))
        if not isinstance(values, dict):
            raise ValueError('数据源配置必须为JSON对象。')
        base = p.parent
    chosen = source or os.environ.get('ROTATION_SOURCE') or values.get('source')
    if not chosen:
        raise ValueError('请设置 --source、ROTATION_SOURCE 或 --config 中的source。可指定本地xlsx或HTTPS下载链接。')
    # Explicit local paths resolve against the caller; paths inside config against config.
    if source or os.environ.get('ROTATION_SOURCE'):
        base = Path.cwd()
    return str(chosen), values, base


def check_xlsx(path):
    if not zipfile.is_zipfile(path):
        raise ValueError('数据源不是完整xlsx，可能正在保存、链接返回登录页或文件已加密；请完成保存/认证后重试。')
    with zipfile.ZipFile(path) as z:
        if 'xl/workbook.xml' not in z.namelist():
            raise ValueError('下载内容不是Excel工作簿。')
        if sum(i.file_size for i in z.infolist()) > 1024 * 1024 * 1024:
            raise ValueError('工作簿解压体积超过1GB；请提供精简工作簿。')


@contextmanager
def workbook_source(source=None, config=None):
    chosen, cfg, base = settings(source, config)
    if chosen.startswith(('https://', 'http://')):
        parts = urlsplit(chosen)
        if parts.scheme != 'https' or parts.username or parts.password:
            raise ValueError('云端文件必须使用HTTPS；认证信息放入环境变量，不能放在URL用户名密码中。')
        header_map = cfg.get('headers_env', {})
        if not isinstance(header_map, dict):
            raise ValueError('headers_env必须是HTTP请求头到环境变量名的映射。')
        headers = {'Accept': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'User-Agent': 'industry-rotation-backtest/1'}
        for header, env_name in header_map.items():
            if not isinstance(env_name, str) or not os.environ.get(env_name):
                raise ValueError(f'缺少认证环境变量：{env_name}')
            headers[header] = os.environ[env_name]
        public_url = urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))
        with tempfile.TemporaryDirectory(prefix='rotation-source-') as temp:
            path = Path(temp) / '资产配置-行业轮动.xlsx'
            req = Request(chosen, headers=headers)
            req._credential_headers = bool(header_map)
            try:
                with build_opener(SafeRedirect()).open(req, timeout=60) as response, path.open('wb') as out:
                    length = 0
                    while True:
                        block = response.read(1024 * 1024)
                        if not block:
                            break
                        length += len(block)
                        if length > MAX_BYTES:
                            raise ValueError('云端工作簿超过100MB下载上限。')
                        out.write(block)
            except HTTPError as exc:
                raise ValueError(f'云端下载失败，HTTP {exc.code}；请检查地址和认证，不使用旧缓存替代。') from None
            except (URLError, TimeoutError) as exc:
                raise ValueError('云端下载失败或超时；请检查网络及读取授权。') from None
            check_xlsx(path)
            yield path, {'kind': 'https', 'location': public_url, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    else:
        if '://' in chosen:
            raise ValueError('仅支持本地xlsx或HTTPS文件下载；其他云端读取方式请先将同一文件下载至本地再传入。')
        path = Path(chosen).expanduser()
        if not path.is_absolute():
            path = base / path
        path = path.resolve()
        check_xlsx(path)
        yield path, {'kind': 'local', 'location': path.name}
