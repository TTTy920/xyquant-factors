"""Analyze authorized index allocation data locally and save JSON and PNG results."""
import argparse
import inspect
import json
import os
from pathlib import Path
import sys
import time
import uuid

sys.dont_write_bytecode=True
from queried_allocation import QueriedAllocation, Reader
from inline_data import NeedData, data_path, file_lock
from allocation import Allocation, AnalysisError

ACTIONS=('status','search','snapshot','compare','compare_indices','history')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=ACTIONS)
    parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('--params',default='{}')
    parser.add_argument('--no-plot',action='store_true')
    args=parser.parse_args()
    if not args.project.is_absolute() or not args.project.is_dir():parser.error('existing absolute project required')
    try:
        params=json.loads(args.params)
        if not isinstance(params,dict):raise AnalysisError('参数须为 JSON 对象')
        method=getattr(Allocation,args.action)
        signature=inspect.signature(method)
        try:signature.bind(None,**params)
        except TypeError as e:raise AnalysisError('参数不匹配：'+str(e)) from None
        reader=Reader(args.project,'query_index_allocation_data')
        with file_lock(reader.lock,deadline=time.time()+30):
            reader.require_catalog()
            engine=QueriedAllocation(reader)
            result=getattr(engine,args.action)(**params)
            folder=data_path(args.project,('results','index-allocation',uuid.uuid4().hex),create=True)
            result_path=folder/'分析结果.json'
            result_path.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2)+'\n',encoding='utf-8')
            images=[]
            if not args.no_plot and args.action not in ('status','search'):
                cache=data_path(args.project,('results','index-allocation','.matplotlib'),create=True)
                os.environ['MPLCONFIGDIR']=str(cache)
                from plots import render
                images=render(args.action,result,folder)
        output={'ok':True,'data_version':reader.version,'result':result,'json_path':str(result_path),'images':images}
        print(json.dumps(output,ensure_ascii=True,allow_nan=False))
        return 0
    except NeedData as error:
        print(json.dumps(error.payload,ensure_ascii=False))
        return 3
    except (AnalysisError,OSError,ValueError,KeyError,TypeError) as error:
        print(json.dumps({'ok':False,'error':str(error),'code':getattr(error,'code','local_data_error'),
                          'details':getattr(error,'details',None)},ensure_ascii=True))
        return 2


if __name__=='__main__':raise SystemExit(main())
