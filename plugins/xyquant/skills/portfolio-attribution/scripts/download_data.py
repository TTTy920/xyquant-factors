"""Download server public data using the data tool's scoped read credential."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.request  # Keep the RC13 transport hook available to isolated hosts.
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import xyquant_resume as resume
    import flat_bundle
    from xyquant_catalog import unique_object
    from download_original import NoRedirect, ORIGIN, file_lock, _publish_file_exclusive, digest
    from xyquant_data import PUBLIC_CACHE, check_kind, data_path
    try:
        import rc15_bridge as _rc15_bridge
    except ImportError:
        _rc15_bridge = None
finally:
    del sys.path[:2]

FILES = {'data.json', 'stock_returns.parquet', 'industry.parquet', 'exposures.parquet', 'factor_returns.parquet'}
GROUP_FILES = {
    'query_stock_data': {'data.json', 'stock_returns.parquet', 'industry.parquet'},
    'query_barra_data': {'data.json', 'exposures.parquet', 'factor_returns.parquet'},
}


def download(job, project, tool=None):
    if not isinstance(job, dict) or job.get('status') != 'ready':
        raise ValueError('请提供就绪的数据任务')
    resume.validate(job, ORIGIN)
    jid = job['id']
    if (type(job.get('bytes')) is not int or not 0 < job['bytes'] <= 1024**3
            or not isinstance(job.get('sha256'), str) or not re.fullmatch('[a-f0-9]{64}', job['sha256'])):
        raise ValueError('数据文件信息无效')
    if flat_bundle.has_flat_fields(job):
        if tool is not None:
            raise ValueError('扁平包请按数据集逐个安装')
        return _flat(job, project, flat_bundle.identify(job))
    tool = tool or (job.get('tool') if job.get('tool') in GROUP_FILES else None)
    if not tool and 'datasets' in job:
        raise ValueError('公共数据表必须指定取数工具')
    expected = GROUP_FILES[tool] if tool else FILES
    if tool:
        if job.get('tool') != tool:
            raise ValueError('数据任务与取数工具不匹配')
        if 'datasets' in job:
            datasets = job['datasets']
            if (not isinstance(datasets, list) or not 1 <= len(datasets) <= 2
                    or any(type(name) is not str or name+'.parquet' not in GROUP_FILES[tool] for name in datasets)
                    or len(set(datasets)) != len(datasets)):
                raise ValueError('数据任务类别无效')
            expected = {'data.json', *[name+'.parquet' for name in datasets]}
    project = Path(project)
    if not project.is_absolute() or not project.is_dir():
        raise ValueError('请指定已有本地项目的绝对路径')
    folder = data_path(project, (*PUBLIC_CACHE, jid), create=True)
    scope = tool or 'legacy'
    cache = data_path(project, (*PUBLIC_CACHE, '.resume', scope), create=True)
    target = folder / 'attribution-data.zip'
    with file_lock(folder / '.xyquant-job.lock'):
        if not check_kind(target, directory=False):
            with file_lock(cache / '.xyquant-bundle.lock'):
                pending = resume.fetch(job, ORIGIN, NoRedirect, cache, 'public-' + scope)
                try:
                    # A stripped flat job must never publish as an old public archive.
                    with zipfile.ZipFile(pending) as archive:
                        if set(archive.namelist()) != expected or len(archive.infolist()) != len(expected):
                            raise ValueError('公共数据包的文件集合无效')
                    _publish_file_exclusive(pending, target)
                except FileExistsError:
                    if not check_kind(target, directory=False):
                        raise ValueError('公共数据提交冲突') from None
                finally:
                    pending.unlink(missing_ok=True)
        if target.stat().st_size != job['bytes'] or digest(target) != job['sha256']:
            raise ValueError('已有缓存与本次数据不一致')
        with tempfile.TemporaryDirectory(dir=data_path(project, (), create=True), prefix='.p') as tmp:
            stage = Path(tmp)
            manifest = _extract(target, stage, expected)
            # All members are checked before publication. Publish data.json last.
            for name in expected:
                check_kind(folder / name, directory=False)
            for name in sorted(expected - {'data.json'}) + ['data.json']:
                os.replace(stage / name, folder / name)
        return folder, manifest


def _checkpoint_folder(project, cache, name, job):
    """Keep the current prefix until a replacement has passed both manifests."""
    key = resume.checkpoint_key(job, 'flat-' + name)
    marker, part = cache / '.xyquant-bundle.json', cache / '.xyquant-bundle.part'
    alternate = (*PUBLIC_CACHE, '.resume', name, key[:16])
    other = data_path(project, alternate)
    if check_kind(marker, directory=False) and check_kind(part, directory=False):
        if marker.stat().st_size <= 1024 and marker.stat().st_nlink == part.stat().st_nlink == 1:
            try:
                old = json.loads(marker.read_bytes())['key']
            except (ValueError, TypeError, KeyError, RecursionError):
                old = None
            if isinstance(old, str) and re.fullmatch('[a-f0-9]{64}', old) and old != key:
                return data_path(project, alternate, create=True), (marker, part)
    if other.exists() and check_kind(other / '.xyquant-bundle.json', directory=False):
        return other, ()
    return cache, ()


def _flat(job, project, name):
    project = Path(project)
    if not project.is_absolute() or not project.is_dir():
        raise ValueError('请指定已有本地项目的绝对路径')
    folder = data_path(project, (*PUBLIC_CACHE, job['id']), create=True)
    cache = data_path(project, (*PUBLIC_CACHE, '.resume', name), create=True)
    target = folder / 'attribution-data.zip'
    with file_lock(folder / '.xyquant-job.lock'), file_lock(cache / '.xyquant-bundle.lock'):
        superseded = ()
        existing = check_kind(target, directory=False)
        if existing:
            if target.stat().st_size != job['bytes'] or digest(target) != job['sha256']:
                raise ValueError('已有缓存与本次数据不一致')
            source = target
        else:
            flat_bundle.check_existing(project, name, job)
            active, superseded = _checkpoint_folder(project, cache, name, job)
            source = resume.fetch(job, ORIGIN, NoRedirect, active, 'flat-' + name)

        def publish():
            if not existing:
                _publish_file_exclusive(source, target)

        try:
            result = flat_bundle.install(source, project, folder, job, name, publish)
            # The dataset lock is still held. No other session's work is scanned.
            for stale in superseded:
                stale.unlink(missing_ok=True)
            return folder, result
        finally:
            if not existing:
                source.unlink(missing_ok=True)


def _extract(target, folder, expected):
    with zipfile.ZipFile(target) as archive:
        if set(archive.namelist())!=expected or len(archive.infolist())!=len(expected) or sum(x.file_size for x in archive.infolist())>2*1024**3:
            raise ValueError('公共数据包的文件集合无效')
        archive.extractall(folder)
    manifest = json.loads((folder/'data.json').read_bytes())
    if manifest.get('origin')!='xyquant_server':
        raise ValueError('公共数据来源无效')
    if set(manifest.get('files', {})) != expected-{'data.json'}:
        raise ValueError('公共数据表集合无效')
    for name, spec in manifest['files'].items():
        if name not in expected or digest(folder/name)!=spec['sha256']:
            raise ValueError('公共数据表校验失败')
    return manifest


def _with_rc15_status(payload, *, exit_code=0, error_code=None, error_message=None):
    if _rc15_bridge is None:
        return dict(payload)
    return _rc15_bridge.attach_flat_download_status(
        payload,
        exit_code=exit_code,
        error_code=error_code,
        error_message=error_message,
    )


def save(jobs, project):
    if not isinstance(jobs, dict):
        raise ValueError('请提供就绪的数据任务')
    if jobs.get('status') == 'ready':
        folder, result = download(jobs, project)
        if "dataset_ids" in jobs:
            return _with_rc15_status(result, exit_code=0)
        if jobs.get('tool') in GROUP_FILES:
            with zipfile.ZipFile(folder/'attribution-data.zip') as archive:
                files = {name: str(folder/name) for name in sorted(archive.namelist())}
            return _with_rc15_status({'status': 'ready', 'output_dir': str(folder), 'files': files}, exit_code=0)
        return _with_rc15_status({'status': 'ready', 'input_config': str(folder/'data.json')}, exit_code=0)
    if set(jobs) != set(GROUP_FILES):
        raise ValueError('请提供股票基础数据和Barra两个就绪任务')
    if any(not isinstance(job, dict) or flat_bundle.has_flat_fields(job) for job in jobs.values()):
        raise ValueError('扁平包请按数据集逐个安装')
    sources = {tool: download(jobs[tool], project, tool) for tool in GROUP_FILES}
    stock_folder, stock = sources['query_stock_data']
    barra_folder, barra = sources['query_barra_data']
    if (set(stock['files']) != GROUP_FILES['query_stock_data']-{'data.json'}
            or set(barra['files']) != GROUP_FILES['query_barra_data']-{'data.json'}):
        raise ValueError('归因需要完整的基础数据和Barra数据包')
    for key in ['start', 'end', 'codes']:
        if stock.get('query', {}).get(key) != barra.get('query', {}).get(key):
            raise ValueError('两个数据任务的日期或股票范围不一致')
    expected_paths = [(stock, 'market', 'stock_returns.parquet'), (stock, 'industry', 'industry.parquet'),
                      (barra, 'exposures', 'exposures.parquet')]
    if any(data.get(key) != name for data, key, name in expected_paths):
        raise ValueError('公共数据表路径无效')
    frequency = barra['query']['frequency']
    if barra.get('factor_returns') != {frequency: 'factor_returns.parquet'}:
        raise ValueError('因子收益率频率或路径无效')
    identity = json.dumps({tool: {'id': jobs[tool]['id'], 'sha256': jobs[tool]['sha256']} for tool in sorted(jobs)}, sort_keys=True).encode()
    folder = data_path(project, (*PUBLIC_CACHE, 'combined', hashlib.sha256(identity).hexdigest()[:32]), create=True)
    config = {'schema_version': 1, 'origin': 'xyquant_server',
              'market': str(stock_folder/'stock_returns.parquet'), 'industry': str(stock_folder/'industry.parquet'),
              'exposures': str(barra_folder/'exposures.parquet'),
              'factor_returns': {frequency: str(barra_folder/'factor_returns.parquet')},
              'factor_columns': barra['factor_columns'], 'calendar': 'derived from stock_returns.date'}
    target = folder/'data.json'
    text = json.dumps(config, ensure_ascii=False, indent=2)+'\n'
    exists = check_kind(target, directory=False)
    if exists and target.read_text(encoding='utf-8') != text:
        raise ValueError('已有本地数据配置与本次任务不一致')
    if not exists:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, delete=False) as stream:
            stream.write(text);pending = Path(stream.name)
        pending.replace(target)
    return _with_rc15_status({'status': 'ready', 'input_config': str(target)}, exit_code=0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__);parser.add_argument('--project', required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(save(json.load(sys.stdin, object_pairs_hook=unique_object), args.project), ensure_ascii=False))
    except resume.BundleError as error:
        err = _with_rc15_status(
            dict(status='error', code=error.code, message=str(error)),
            exit_code=2,
            error_code=error.code,
            error_message=str(error),
        )
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
    except Exception:
        msg = '请检查数据任务、权限、项目目录及数据完整性。'
        err = _with_rc15_status(dict(status='error', message=msg), exit_code=2, error_message=msg)
        print(json.dumps(err, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
