"""Extract the authorized research snapshot into a writable task directory."""
from pathlib import Path
import gzip,hashlib,json,os,shutil,tempfile

def research_root():
 # When a task pins a specific version, never follow another task's later update.
 import re, sys
 sys.path.insert(0,str(Path(__file__).resolve().parents[3]))
 try:
  from xyquant_data import data_path
 finally:
  sys.path.pop(0)
 parts=('inputs','esg')
 project=Path.cwd()
 base=data_path(project,parts)
 version=os.environ.get('FUND_ESG_VERSION')
 if not version:
  pointer=data_path(project,parts,base/'current',directory=False)
  if not pointer.exists():raise ValueError('请先通过 query_esg_data 获取本项目的研究包。')
  version=pointer.read_text('ascii').strip()
 if not re.fullmatch('[a-f0-9]{64}',version):raise ValueError('ESG 研究包版本无效。')
 root=data_path(project,parts+(version,))
 if not (root/'assets/research-data/manifest.json').is_file():raise ValueError('ESG 研究包不完整，请重新取数。')
 return root

def research_db():
 explicit=os.environ.get('FUND_ESG_DB')
 if explicit:return Path(explicit)
 directory=Path(os.environ.get('FUND_ESG_DATA_DIR',str(research_root()/'work')))
 target=directory/'fund_esg.sqlite'
 if target.exists():return target
 bundle=research_root()/'assets/research-data'
 source=bundle/'fund_esg.sqlite.gz'
 if not source.is_file():raise ValueError('研究库缺失，请重新取数。')
 manifest=json.loads((bundle/'manifest.json').read_text('utf-8'))
 if hashlib.sha256(source.read_bytes()).hexdigest()!=manifest['compressed_sha256']:raise ValueError('研究数据包校验失败')
 directory.mkdir(parents=True,exist_ok=True)
 fd,name=tempfile.mkstemp(prefix='fund-esg-',suffix='.sqlite',dir=directory);os.close(fd)
 temp=Path(name)
 try:
  with gzip.open(source,'rb') as inp,temp.open('wb') as out:shutil.copyfileobj(inp,out)
  if not target.exists():os.replace(temp,target)
 finally:temp.unlink(missing_ok=True)
 return target
