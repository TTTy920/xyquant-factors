"""Receive authorized raw CSV inputs for local divergence calculations."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time
import zipfile

PLUGIN=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(PLUGIN),str(PLUGIN/'shared'),str(PLUGIN/'skills/portfolio-attribution/scripts')]
from xyquant_data import data_path
from xyquant_download import DownloadError, file_lock
from download_original import transfer
from mcp_receive import MAX_JOB_BYTES, receive_job

CONTRACT='xyquant-divergence-inputs-v1'
DATASET='financing_turnover_divergence'
FILES={'signals.csv','equity.csv','equity_csi2000.csv','equity_industry.csv','bonds.csv'}
PARTS=('inputs','divergence')
MAX_BYTES=64*1024**2


def require(condition):
    if not condition:raise ValueError('背离输入数据无效或下载已过期')


def checksum(value):
    return isinstance(value,str) and re.fullmatch(r'[a-f0-9]{64}',value) is not None


def valid_time(value):
    return type(value) in (int,float) and math.isfinite(value) and value>time.time()


def save(project,job):
    require(isinstance(job,dict) and job.get('status')=='ready' and job.get('tool')=='query_market_observation'
            and job.get('datasets')==['divergence_inputs'] and job.get('server_contract')==CONTRACT)
    require(isinstance(job.get('data_version'),str) and re.fullmatch(r'[a-f0-9]{24}',job['data_version'])
            and checksum(job.get('sha256')) and checksum(job.get('manifest_sha256'))
            and type(job.get('bytes')) is int and 0<job['bytes']<=MAX_BYTES and valid_time(job.get('expires_at')))
    require(isinstance(job.get('download'),dict) and valid_time(job['download'].get('expires_at')))
    parent=data_path(project,PARTS,create=True)
    target=data_path(project,PARTS,parent/'current',directory=True)
    with file_lock(parent/'.xyquant-install.lock',deadline=time.time()+30):
        with tempfile.TemporaryDirectory(prefix='.download-',dir=parent) as tmp:
            temporary=Path(tmp);path=temporary/'inputs.zip';transfer(job,path)
            stage=temporary/'current';stage.mkdir()
            with zipfile.ZipFile(path) as z:
                entries=z.infolist()
                require(len(entries)==6 and {i.filename for i in entries}==FILES|{'divergence-inputs.json'}
                        and not any(stat.S_IFMT(i.external_attr>>16)==stat.S_IFLNK for i in entries)
                        and sum(i.file_size for i in entries)<=MAX_BYTES
                        and z.getinfo('divergence-inputs.json').file_size<=MAX_JOB_BYTES)
                raw=z.read('divergence-inputs.json')
                require(hashlib.sha256(raw).hexdigest()==job['manifest_sha256'])
                m=json.loads(raw)
                require(isinstance(m,dict) and m.get('schema_version')==1 and m.get('origin')=='xyquant_server'
                        and m.get('server_contract')==CONTRACT and m.get('dataset')==DATASET
                        and m.get('data_version')==job['data_version'] and m.get('expires_at')==job['expires_at']
                        and valid_time(m.get('expires_at')))
                created=m.get('created_at')
                require(type(created) in (int,float) and math.isfinite(created) and 0<m['expires_at']-created<=3600)
                require(isinstance(m.get('files'),dict) and set(m['files'])==FILES)
                for name,spec in m['files'].items():
                    require(isinstance(spec,dict) and set(spec)=={'bytes','sha256'} and type(spec['bytes']) is int
                            and 0<spec['bytes']<=MAX_BYTES and checksum(spec['sha256'])
                            and z.getinfo(name).file_size==spec['bytes'])
                    raw=z.read(name)
                    require(len(raw)==spec['bytes'] and hashlib.sha256(raw).hexdigest()==spec['sha256'])
                    (stage/name).write_bytes(raw)
            version_bytes=(json.dumps(m['files'],ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
            require(hashlib.sha256(version_bytes).hexdigest()[:24]==job['data_version'])
            (stage/'.xyquant-source.json').write_text(json.dumps({'manifest':m,'manifest_sha256':job['manifest_sha256']},ensure_ascii=False),encoding='utf-8')
            data_path(project,PARTS,target,directory=True)
            previous=temporary/'previous'
            if target.exists():os.replace(target,previous)
            try:os.replace(stage,target)
            except BaseException:
                if previous.exists():os.replace(previous,target)
                raise
    return dict(status='ready',path=str(target),data_version=job['data_version'],files=sorted(FILES))


def accept(project,job_id,raw):
    try:
        require(0<len(raw)<=MAX_JOB_BYTES);job=json.loads(raw)
        require(isinstance(job,dict) and job.get('id')==job_id)
        return save(project,job)
    except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile,DownloadError):
        return dict(status='failed',message='背离原始数据下载或校验失败，请检查本次任务、票据及数据版本')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('save','receive'))
    parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('--job',required=True)
    parser.add_argument('--wait-seconds',type=int,default=120,choices=range(15,241),metavar='15..240')
    args=parser.parse_args()
    if not args.project.is_absolute() or not args.project.is_dir() or not re.fullmatch(r'[a-f0-9]{32}',args.job):
        parser.error('existing absolute project and valid job ID required')
    result=(accept(args.project,args.job,sys.stdin.buffer.read(MAX_JOB_BYTES+1)) if args.action=='save'
            else receive_job(args.job,args.wait_seconds,lambda raw:accept(args.project,args.job,raw)))
    print(json.dumps(result,ensure_ascii=True))
    return 0 if result['status']=='ready' else 2


if __name__=='__main__':
    raise SystemExit(main())
