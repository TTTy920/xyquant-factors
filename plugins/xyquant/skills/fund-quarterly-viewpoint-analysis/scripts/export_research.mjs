import fs from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
import {Workbook,SpreadsheetFile} from '@oai/artifact-tool';
export function documentFor(raw){
 const python=process.env.FUND_PYTHON||'python3';
 const result=spawnSync(python,[fileURLToPath(new URL('./research_outputs.py',import.meta.url)),'--input','-','--format','json','--out','-'],{input:JSON.stringify(raw),encoding:'utf8',maxBuffer:128*1024*1024});
 if(result.error||result.status!==0)throw new Error('研究结果规范化失败：'+(result.error?.message||result.stderr));
 return JSON.parse(result.stdout);
}
export async function exportResearch(raw,output){
 const d=documentFor(raw),wb=Workbook.create(),recs=new Map(d.records.map(r=>[r.record_id,r]));
 const meta=r=>[r.record_id,r.fund_name,r.fund_code,r.fund_type,r.period,r.managers,r.co_managed===true?'共同管理':r.co_managed===false?'名单单经理':'名单未提供'];
 const mh=['记录ID','基金名称','基金代码','产品类型','报告期','季度经理名单','共同管理'];
 const summary=d.judgments.map(j=>[...meta(recs.get(j.record_id)),j.judgment_id,j.object,j.detail,j.direction,j.state,j.nature,j.horizon,j.logic]);
 const detail=d.judgments.map(j=>[...meta(recs.get(j.record_id)),j.judgment_id,j.object,j.detail,j.direction,j.state,j.nature,j.horizon,j.time_expression,j.observation_period,j.forecast_expression,j.time_basis,j.relative_to,j.comparison_basis,j.absolute_direction,j.logic,j.conditional,j.trigger,j.qualifiers.join('、'),j.risks.join('、'),j.evidence_ids.join('、'),j.related_passage_ids.join('、'),JSON.stringify(d.roster_changes.filter(e=>e.fund_code===recs.get(j.record_id).fund_code&&(e.period===recs.get(j.record_id).period||e.previous_period===recs.get(j.record_id).period))),JSON.stringify(j)]);
 const materials=[];
 for(const p of d.passages)for(const occ of p.occurrences){const r=recs.get(occ.record_id);materials.push([...meta(r),p.passage_id,p.kind,p.quote,JSON.stringify(p.quote),occ.start,occ.end,r.source_file,r.source_sheet,r.source_cell,r.text_hash]);}
 const evidence=d.evidence.map(e=>{const r=recs.get(e.record_id);return [...meta(r),e.judgment_id,e.evidence_id,e.quote,JSON.stringify(e.quote),e.start,e.end,r.source_file,r.source_sheet,r.source_cell];});
 const metricRows=Object.values(d.metrics).filter(m=>m&&typeof m==='object'&&m.label).map(m=>[m.label,m.numerator,m.denominator,m.value]);
 const method=[...metricRows,['统计单位',d.metrics.unit],['分母口径',d.metrics.definition_text||d.metrics.note||'按原查询声明'],...d.roster_changes.map((e,i)=>['名单变化'+(i+1),JSON.stringify(e)]),['样本范围',d.scope],['数据类型',d.test_only?'合成测试数据，不是真实研究':'真实研究材料'],...d.notes.map((s,i)=>['研究说明'+(i+1),s]),['内容指纹',d.content_digest],['分析规则',d.audit.rule_version],['原始结果指纹',d.audit.input_digest],['技术底稿',JSON.stringify(d.audit)],['分段说明','仅分段列清单中的字段按逻辑行ID和序号逐字拼接；其余短字段取首段，不能按片段是否相同猜测；记录ID、观点ID、原文ID及证据ID用于关联。安全转义列列出本片段添加U+2060不可见安全前缀的列；先按该清单去掉一个U+2060前缀，再拼接长字段，最后解析原文JSON即可恢复精确字符串。']];
 function letters(n){let x='';for(n++;n;n=Math.floor((n-1)/26))x=String.fromCharCode(65+(n-1)%26)+x;return x;}
 let tableId=0;
 function sheet(name,headers,rows){
  const sh=wb.worksheets.add(name);sh.showGridLines=false;const expanded=[];
  rows.forEach((row,index)=>{const parts=row.map(v=>typeof v==='string'?Array.from(v):null),count=Math.max(1,...parts.map(v=>v?Math.ceil(v.length/900):1));for(let part=0;part<count;part++)expanded.push([index+1,part+1,count,JSON.stringify(headers.filter((_,c)=>parts[c]&&parts[c].length>900)),...row.map((v,c)=>parts[c]&&parts[c].length>900?parts[c].slice(part*900,(part+1)*900).join(''):v??null)]);});
  const hh=['逻辑行ID','分段序号','分段总数','分段列','安全转义列',...headers];const protectedRows=expanded.map(row=>{const escaped=[];const data=row.slice(4).map((v,c)=>{if(typeof v==='string'&&/^[=+@'\-]/.test(v)){escaped.push(headers[c]);return '\u2060'+v;}return v;});return [...row.slice(0,4),JSON.stringify(escaped),...data];});const body=protectedRows.length?protectedRows:[hh.map((_,i)=>i===3||i===4?'[]':i===5?'当前无本口径记录':null)];const values=[hh,...body];
  sh.getRangeByIndexes(0,0,values.length,hh.length).values=values.map((row,i)=>row.map((v,c)=>i&&hh[c]==='报告期'&&typeof v==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(v)?new Date(v+'T00:00:00Z'):v));
  sh.getRangeByIndexes(0,0,values.length,hh.length).format={font:{name:'Arial',size:11,color:'#263e50'},verticalAlignment:'top',wrapText:true};
  const table=sh.tables.add(`A1:${letters(hh.length-1)}${values.length}`,true,'ResearchTable'+(++tableId));table.showFilterButton=true;table.showBandedRows=true;
  sh.getRangeByIndexes(0,0,1,hh.length).format={fill:'#304f68',font:{name:'Arial',size:11,bold:true,color:'#FFFFFF'},rowHeight:34};
  hh.forEach((h,c)=>{sh.getRangeByIndexes(0,c,values.length,1).format.columnWidth=/原文|证据语句|JSON|判断依据|说明|归属|元数据|内容/.test(h)?85:/ID|指纹/.test(h)?31:20;if(h==='报告期')sh.getRangeByIndexes(1,c,body.length,1).setNumberFormat('yyyy-mm-dd');if(h==='方向'){const rr=sh.getRangeByIndexes(1,c,body.length,1);for(const [label,color,bg] of [['乐观','#365b4b','#eaf2ed'],['悲观','#805752','#f6edeb'],['中性','#596470','#edf0f3']])rr.conditionalFormats.add('cellIs',{operator:'equal',formula:'"'+label+'"',format:{fill:bg,font:{color}}});}});
  for(let i=1;i<values.length;i++){const lines=Math.max(...values[i].map((v,c)=>Math.ceil(Array.from(String(v??'')).reduce((n,ch)=>n+(ch.charCodeAt(0)>255?2:1),0)/(/原文|JSON|判断依据|说明/.test(hh[c])?85:20))));sh.getRangeByIndexes(i,0,1,hh.length).format.rowHeight=Math.min(409,Math.max(30,lines*15+12));}
  sh.freezePanes.freezeRows(1);return sh;
 }
 sheet('观点总览',[...mh,'观点ID','观点对象','细分范围','方向','状态','性质','观点期限','判断依据'],summary);
 sheet('观点明细',[...mh,'观点ID','观点对象','细分范围','方向','状态','性质','观点期限','原文时间表达','观察期间','预测原文期限','时间口径','相对比较对象','比较依据','绝对价格方向','判断依据','是否条件性','触发条件','限定措辞','风险','证据ID','相关原文ID','名单变更关联JSON','结构化明细JSON'],detail);
 sheet('相关原文',[...mh,'原文ID','材料类型','完整相关原文','原文JSON','起始字符','结束字符','来源文件','来源工作表','来源单元格','文本哈希'],materials);
 sheet('关键证据',[...mh,'观点ID','证据ID','关键证据语句','证据JSON','起始字符','结束字符','来源文件','来源工作表','来源单元格'],evidence);
 const methods=sheet('研究口径',['指标或项目','分子或内容','分母','比例'],method);
 if(metricRows.length)methods.getRangeByIndexes(1,8,metricRows.length,1).setNumberFormat('0.0%');
 wb.recalculate();
 console.log((await wb.inspect({kind:'table',range:'研究口径!F1:I6',include:'values',tableMaxRows:6,maxChars:1500})).ndjson);
 if(process.env.FUND_EXPORT_PREVIEW){for(const [name,range] of [['观点总览','K1:R3'],['观点明细','L1:S3'],['相关原文','K1:M3'],['关键证据','K1:M3'],['研究口径','F1:I6']]){const blob=await wb.render({sheetName:name,range,scale:1,format:'png'});await fs.writeFile(`${process.env.FUND_EXPORT_PREVIEW}-${name}.png`,new Uint8Array(await blob.arrayBuffer()));}}
 await (await SpreadsheetFile.exportXlsx(wb)).save(output);console.log('Saved',output);
}
