"""Small deterministic raw tables, served through the real local page receiver."""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
PLUGIN=ROOT/'plugins/xyquant'
sys.path[:0]=[str(PLUGIN/'shared'),str(PLUGIN/'skills/etf-index-allocation-research/scripts')]
from inline_data import Reader,NeedData,write


def response(request, rows, columns, *, date_column=None, **metadata):
    available=None;requested=None
    if date_column:
        dates=sorted({r[date_column] for r in rows})
        available={'start':dates[0] if dates else None,'end':dates[-1] if dates else None}
        if 'date' in request:
            value=request['date'];rows=[r for r in rows if r[date_column].startswith(value)]
            requested={'start':value,'end':value}
        else:
            a=request.get('start',available['end']);b=request.get('end',available['end'])
            rows=[r for r in rows if a<=r[date_column]<=b] if a else []
            requested={'start':a,'end':b}
    total=len(rows);offset=request['offset'];limit=request['limit']
    # Small pages exercise the actual continuation loop even on tiny fixtures.
    rows=rows[offset:offset+min(limit,2)]
    following=offset+len(rows) if offset+len(rows)<total else None
    return {'delivery':'inline','dataset':request['dataset'],'data_version':request['data_version'],'query':request,
            'rows':rows,'columns':columns,'total_rows':total,'returned_rows':len(rows),'offset':offset,'limit':limit,
            'next_offset':following,'next_request':{**request,'offset':following} if following is not None else None,
            'date_column':date_column,'available_range':available,'requested_range':requested,**metadata}


def initialize(project,tool):
    reader=Reader(project,tool)
    reader.begin({'data_version':reader.prefix+'-'+'a'*32,'calculation_location':'local_skill'})
    return reader


def finish(operation, reader, provider):
    requests=[]
    for _ in range(200):
        try:return operation(),requests
        except NeedData as error:
            req=error.payload
            requests.append(req['arguments'])
            write(Path(req['response_file']),provider(req['arguments']))
            reader.ingest(req['request_file'],req['response_file'])
    raise AssertionError('Query loop did not terminate')
