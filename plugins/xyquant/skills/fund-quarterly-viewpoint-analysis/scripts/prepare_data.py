"""Mentor V2 Excel: A:F base, G:Y quarterly managers, Z:AR text. Never modifies input."""
import argparse,collections,csv,datetime,gzip,json,sys
from pathlib import Path
import openpyxl
from common import digest,dumps
from data_access import filehash,build,LocalData,set_csv_field_limit
from text_cleaning import clean
from manager_names import parse_managers
from fund_quarterly_layout import detect_layout

def serial(v):return v.isoformat() if isinstance(v,(datetime.date,datetime.datetime)) else v

def prepare(source,out,baseline=None,samples=None):
    source=Path(source);out=Path(out)
    if (out/'quarterly-v02.sqlite').exists():raise ValueError('目标库已存在，拒绝覆盖；请指定新目录')
    out.mkdir(parents=True,exist_ok=True);source_hash=filehash(source);version='mentor-v2-'+source_hash[:16]
    old={}
    if baseline:
        set_csv_field_limit()
        with gzip.open(baseline,'rt',encoding='utf-8-sig',newline='') as f:
            for r in csv.DictReader(f):old[r['记录ID']]=(r['原始值JSON'],r['文本SHA256'],r['来源单元格'])
    sm=json.loads(Path(samples).read_text()) if samples else [];wanted={r['record_id']:r for r in sm};updated=[];sample_checks=[]
    wb=openpyxl.load_workbook(source,read_only=True,data_only=False)
    if len(wb.worksheets)!=1:raise ValueError('需要明确单一来源工作表')
    sheet=wb.worksheets[0];layout=detect_layout(sheet);header_row=layout['header_row'];periods=layout['periods'];period_count=layout['count'];text_start=layout['text_start']
    it=sheet.iter_rows(min_row=header_row+1,max_col=layout['width'],values_only=True)
    seen=set();statuses=collections.Counter();types=collections.Counter();per={p:{'records':0,'valid_texts':0,'missing_texts':0,'manager_lists':0,'multiple_manager_lists':0,'chars':0,'unique':{}} for p in periods}
    hist_unique={};lengths=[];manager_names=set();raw_equal=hash_equal=0;differences=[];manager_lists=multi=valid_multi=missing_manager_valid=0;changed_raw=changed_set=e_diff_raw=e_diff_set=0;relation_count=0
    columns=['基金代码','基金名称','基金成立日','投资类型','基金经理','基金类型','报告期','原始文本','清洗后文本','数据状态','记录ID','来源文件','来源工作表','来源单元格','原始值类型','原始值JSON','清洗说明','文本SHA256','文本字数','季度经理原始值JSON','季度经理名单','季度经理人数','经理来源单元格','数据版本']
    with gzip.open(out/'基金报告期长表-v02.csv.gz','wt',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns);w.writeheader()
        for rownum,row in enumerate(it,header_row+1):
            if not any(v is not None for v in row):continue
            code=str(row[0]);assert row[0] is not None and code not in seen;seen.add(code);types[str(row[5])]+=1
            nonempty_raw=[];nonempty_sets=[]
            for k,p in enumerate(periods):
                manager=row[6+k];v=row[text_start+k]
                if any(isinstance(x,str) and x.startswith('=') for x in [manager,v]):raise ValueError(f'发现公式：第{rownum}行，未使用未验证缓存')
                names=parse_managers(manager);manager_names.update(names);count=len(names);manager_lists+=bool(count);multi+=count>1;relation_count+=count
                if count:nonempty_raw.append(tuple(names));nonempty_sets.append(tuple(sorted(names)))
                c,status,note=clean(v);statuses[status]+=1;h=digest(c) if c else '';rid=code+'_'+p;cell=openpyxl.utils.get_column_letter(text_start+1+k)+str(rownum);mc=openpyxl.utils.get_column_letter(7+k)+str(rownum)
                raw=json.dumps(v,ensure_ascii=False,default=serial);original=v if v is not None else ''
                rec=dict(zip(columns[:6],[serial(x) for x in row[:6]]));rec.update({'报告期':p,'原始文本':original,'清洗后文本':c,'数据状态':status,'记录ID':rid,'来源文件':source.name,'来源工作表':sheet.title,'来源单元格':cell,'原始值类型':type(v).__name__,'原始值JSON':raw,'清洗说明':note,'文本SHA256':h,'文本字数':len(c),'季度经理原始值JSON':json.dumps(manager,ensure_ascii=False),'季度经理名单':','.join(names),'季度经理人数':count,'经理来源单元格':mc,'数据版本':version});w.writerow(rec)
                pp=per[p];pp['records']+=1;pp['valid_texts']+=bool(c);pp['missing_texts']+=not bool(c);pp['manager_lists']+=bool(count);pp['multiple_manager_lists']+=count>1
                if c:pp['unique'][h]=len(c);pp['chars']+=len(c);hist_unique[h]=len(c);lengths.append(len(c));valid_multi+=count>1;missing_manager_valid+=not bool(count)
                if baseline:
                    if rid not in old:raise ValueError('基线缺少记录：'+rid)
                    prev=old[rid];same=json.loads(prev[0])==v;raw_equal+=same;hash_equal+=prev[1]==h
                    if not same or prev[1]!=h:differences.append({'record_id':rid,'raw_equal':same,'clean_hash_equal':prev[1]==h})
                if rid in wanted:
                    item={**wanted[rid],'source_file':source.name,'source_sheet':sheet.title,'source_cell':cell,'manager_source_cell':mc,'text_hash':h,'data_version':version};updated.append(item)
                    sample_checks.append({'sample_id':item['sample_id'],'record_id':rid,'raw_equal':baseline and json.loads(old[rid][0])==v,'clean_hash_equal':baseline and old[rid][1]==h,'valid':bool(c),'old_source_cell':old[rid][2] if baseline else None,'new_source_cell':cell,'manager_source_cell':mc})
            changed_raw+=len(set(nonempty_raw))>1;changed_set+=len(set(nonempty_sets))>1
            e=parse_managers(row[4]);last=parse_managers(row[6+period_count-1]);e_diff_raw+=e!=last;e_diff_set+=set(e)!=set(last)
    wb.close();assert filehash(source)==source_hash
    if baseline and len(old)!=len(seen)*period_count:raise ValueError('新旧基金报告期记录数量不同')
    pp=[]
    for p,d in per.items():
        u=d.pop('unique');d.update({'period':p,'unique_texts':len(u),'dedup_chars':sum(u.values()),'duplicate_excess':d['valid_texts']-len(u)});pp.append(d)
    updated.sort(key=lambda x:x['sample_id']);sample_checks.sort(key=lambda x:x['sample_id'])
    if samples and len(updated)!=len(sm):raise ValueError('样本记录未全部匹配')
    (out/'sample_manifest.json').write_text(dumps(updated),encoding='utf-8');(out/'sample_source_checks.json').write_text(dumps(sample_checks),encoding='utf-8')
    lengths.sort();stats={'data_version':version,'source_file':str(source.resolve()),'source_sha256':source_hash,'source_sheet':sheet.title,'header_row':header_row,'manager_columns':layout['manager_columns'],'text_columns':layout['text_columns'],'funds':len(seen),'records':len(seen)*period_count,'valid_texts':len(lengths),'missing_texts':len(seen)*period_count-len(lengths),'fund_types':dict(types),'statuses':dict(statuses),'periods':pp,'lengths':{'min':lengths[0],'median':lengths[len(lengths)//2],'p95':lengths[int(len(lengths)*.95)],'max':lengths[-1]},'all_history_unique_texts':len(hist_unique),'quarterly_manager_lists':manager_lists,'multiple_manager_lists':multi,'valid_texts_multiple_managers':valid_multi,'valid_texts_missing_managers':missing_manager_valid,'funds_roster_changed_order_sensitive':changed_raw,'funds_roster_changed_name_set':changed_set,'E_vs_latest_order_sensitive':e_diff_raw,'E_vs_latest_name_set':e_diff_set,'manager_name_count':len(manager_names),'manager_relation_rows':relation_count,'baseline_raw_equal':raw_equal,'baseline_clean_hash_equal':hash_equal,'differences':differences,'source_unchanged':True}
    (out/'data-statistics.json').write_text(dumps(stats),encoding='utf-8')
    result=build(out/'基金报告期长表-v02.csv.gz',out/'quarterly-v02.sqlite',out/'sample_manifest.json')
    d=LocalData(out/'quarterly-v02.sqlite')
    with d.db:
        d.setmeta('dataset_id',version);d.setmeta('source_excel_sha256',source_hash);d.setmeta('source_excel_file',source.name);d.setmeta('manager_columns',layout['manager_columns']);d.setmeta('text_columns',layout['text_columns'])
    d.close()
    (out/'database-build.json').write_text(dumps(result),encoding='utf-8');return stats

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',required=True);p.add_argument('--out',required=True);p.add_argument('--baseline');p.add_argument('--samples');a=p.parse_args()
    print(dumps(prepare(a.input,a.out,a.baseline,a.samples)))
