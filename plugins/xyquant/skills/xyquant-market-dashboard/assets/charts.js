let horizon=20, valueDays=60;
const byId=id=>document.getElementById(id);
const num=(x,p=2)=>x.toLocaleString('en-US',{minimumFractionDigits:p,maximumFractionDigits:p});
const shortDate=d=>d.slice(5).replace('-','/');
const blue='#04287E',gold='#DF2023',green='#078354',red='#DF2023';
const tick=(x,y,str,anchor='middle',color='')=>'<text x="'+x+'" y="'+y+'" text-anchor="'+anchor+'" style="fill:'+color+'">'+str+'</text>';
function bounds(values,count){
 const lo=Math.min(...values),hi=Math.max(...values),span=hi-lo||hi*.01;
 const base=10**Math.floor(Math.log10(span/count));
 const step=[1,1.25,1.5,2,2.5,3,4,5,6,7.5,8,10,12,15,20].map(n=>n*base).find(s=>s*count>=span*1.1);
 const start=Math.floor(((lo+hi-step*count)/2)/(step/10))*(step/10);
 return [start,start+step*count];
}
function plot(container,points,dual){
 const w=Math.max(270,Math.round(container.getBoundingClientRect().width));
 const h=dual?(w<600?264:310):172;
 const left=dual?44:63,right=dual?60:12,top=17,bottom=h-30;
 const width=w-left-right,x=i=>left+width*i/(points.length-1);
 const p=dual?2:1,steps=dual?4:2;
 const [lo,hi]=bounds(points.map(r=>r[p]),steps);
 const y=v=>bottom-(v-lo)*(bottom-top)/(hi-lo);
 const yp=v=>bottom-v*(bottom-top)/100;
 let svg='';
 for(let i=0;i<=steps;i++){
  const pos=bottom-i*(bottom-top)/steps;
  svg+='<line stroke="#dce4ee" stroke-dasharray="4 3" x1="'+left+'" y1="'+pos+'" x2="'+(w-right)+'" y2="'+pos+'"/>';
  const label=num(lo+(hi-lo)*i/steps,0);
  if(dual){
   svg+=tick(left-9,pos+4,i*25+'%','end',blue)+tick(w-right+9,pos+4,label,'start',gold);
  }else svg+=tick(left-7,pos+4,label,'end');
 }
 const intervals=Math.min(points.length-1,dual&&w>680?6:w>450?4:2);
 for(let i=0;i<=intervals;i++){
  const j=Math.round(i*(points.length-1)/intervals);
  svg+=tick(x(j),h-6,shortDate(points[j][0]),i===intervals&&!dual?'end':'middle');
 }
 function curve(col,scale,color,weight){
  const path=points.map((r,i)=>(i?'L':'M')+x(i).toFixed(1)+' '+scale(r[col]).toFixed(1)).join(' ');
  return '<path d="'+path+'" fill="none" stroke="'+color+'" stroke-width="'+weight+'" stroke-linecap="round" stroke-linejoin="round"/>';
 }
 svg+=curve(p,y,dual?gold:blue,dual?2.45:2.1);
 if(dual)svg+=curve(1,yp,blue,2.85);
 function dot(i,cy,color,r){
  return '<circle cx="'+x(i)+'" cy="'+cy+'" r="'+r+'" fill="'+color+'" stroke="white" stroke-width="1.2"/>';
 }
 if(dual){
  svg+=dot(points.length-1,y(points.at(-1)[2]),gold,4.6)+dot(points.length-1,yp(points.at(-1)[1]),blue,4.6);
 }else{
  points.forEach((row,i)=>{
   if(i>0&&(row[2]>.1||row[3]>.1))svg+=dot(i,y(row[1]),row[2]>.1?red:green,4.4);
  });
 }
 const label=dual?'股债性价比2.0分位与万得全A收盘点位':container.closest('figure').querySelector('h3').textContent+'走势与泡沫触发日';
 container.innerHTML='<svg role="img" aria-label="'+label+'" viewBox="0 0 '+w+' '+h+'">'+svg+'<line class="cursor" visibility="hidden" y1="'+top+'" y2="'+bottom+'" stroke="#7187a1" stroke-dasharray="3 3"/></svg><div class="tip" hidden></div>';
 const guide=container.querySelector('.cursor'),tip=container.querySelector('.tip');
 function show(e){
  const rect=container.getBoundingClientRect();
  const i=Math.max(0,Math.min(points.length-1,Math.round(((e.clientX-rect.left)*w/rect.width-left)*(points.length-1)/width)));
  const r=points[i];
  guide.setAttribute('x1',x(i));guide.setAttribute('x2',x(i));guide.setAttribute('visibility','visible');
  tip.innerHTML=r[0]+'<br>'+(dual?'2.0 分位　'+num(r[1],1)+'%<br>万得全 A　'+num(r[2])+' 点':'收盘　'+num(r[1])+' 点<br>正向　'+num(r[2]*100)+'%<br>负向　'+num(r[3]*100)+'%'+(i===0?'<br>区间基日':''));
  tip.hidden=false;tip.style.top='8px';
  tip.style.left=Math.max(0,Math.min(w-tip.offsetWidth,x(i)>w/2?x(i)-tip.offsetWidth-9:x(i)+9))+'px';
 }
 container.onpointermove=show;container.onpointerdown=show;
 container.onpointerleave=()=>{tip.hidden=true;guide.setAttribute('visibility','hidden')};
}
function stats(item){
 const points=item.points.slice(-horizon-1),windowRows=points.slice(1);
 const pos=windowRows.filter(r=>r[2]>.1).length,neg=windowRows.filter(r=>r[3]>.1).length;
 const repeated=[2,3].some(col=>windowRows.filter((r,i)=>r[col]>.1&&(!i||windowRows[i-1][col]<=.1)).length>=2);
 const last=points.at(-1),ret=100*(last[1]/points[0][1]-1);
 return {...item,points,pos,neg,repeated,ret,live:last[2]>.1||last[3]>.1};
}
function renderValue(){if(!valuation.length)return;plot(byId('valueplot'),valuation.slice(-valueDays),true)}
function renderBubble(){if(!series.length)return;
 const rows=series.map(stats);
 const hits=rows.filter(s=>s.pos||s.neg);
 const repeat=hits.filter(s=>s.repeated);
 const all=rows.filter(s=>s.live);
 const caption='近 '+horizon+' 个交易日，'+rows.length+' 只指数中有 '+hits.length+' 只出现过'+(hits.length&&hits.every(s=>!s.pos)?'负向':'')+'泡沫信号，其中 '+repeat.length+' 只同向复现。';
 const counts=['A股','港股','合计'].map(key=>{
  const group=rows.filter(s=>key==='合计'||s.market===key);
  const nums=[group.length,group.filter(s=>s.pos||s.neg).length,group.filter(s=>s.pos).length,group.filter(s=>s.neg).length,group.filter(s=>s.repeated).length,group.filter(s=>s.live).length];
  return '<tr><td>'+(key==='合计'?key:key+' '+shortDate(group[0]?.points.at(-1)[0]||''))+'</td>'+nums.map(n=>'<td>'+n+'</td>').join('')+'</tr>';
 }).join('');
 let details=repeat.length?'复现指数为'+repeat.map(r=>r.name).join('、')+'。':'';

 byId('bubbleSummary').innerHTML='<p class="line">'+caption+'</p><div class="overflow"><table class="countTable"><thead><tr><th>市场</th><th>覆盖</th><th>出现过</th><th>正向</th><th>负向</th><th>复现</th><th>最新日</th></tr></thead><tbody>'+counts+'</tbody></table></div><p class="method">'+details+'</p>';
 const featured=hits.length?hits:rows.filter(s=>['万得全A','沪深300','恒生指数'].includes(s.name));
 const other=rows.filter(s=>!featured.includes(s));
 function makeCards(container,list){
  container.replaceChildren();
  list.forEach(s=>{
   const f=document.createElement('figure');f.className='mini';
   const peak=Math.max(...s.points.slice(1).map(r=>Math.max(r[2],r[3])));
   const signal=[s.pos?'正向触发 '+s.pos+' 日':'',s.neg?'负向触发 '+s.neg+' 日':'',s.repeated?'复现':''].filter(Boolean).join(' · ')||'未触发';
   f.innerHTML='<div class="minititle"><h3>'+s.name+'</h3><span class="windowReturn"><span>近 '+horizon+' 日涨跌幅</span> <strong class="'+(s.ret>0?'up':'down')+'">'+(s.ret>0?'+':'')+num(s.ret)+'%</strong></span></div><div class="miniinfo"><span>'+signal+'</span><span>最高置信度 '+num(peak*100,1)+'%</span></div><div class="plotframe"></div>';
   container.append(f);plot(f.querySelector('.plotframe'),s.points,false);
  });
 }
 makeCards(byId('miniGrid'),featured);
 const rest=byId('rest');
 rest.hidden=!other.length;
 byId('restlabel').textContent='其余 '+other.length+' 只指数的价格走势';
 const drawRest=()=>makeCards(byId('restGrid'),other);
 rest.ontoggle=()=>{if(rest.open)drawRest()};
 if(rest.open)drawRest();else byId('restGrid').replaceChildren();
}
for(const id of ['vbuttons','bbuttons']){
 const group=byId(id);if(!group)continue;
 group.querySelectorAll('button').forEach(button=>button.onclick=()=>{
  group.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
  if(id==='vbuttons'){valueDays=Number(button.dataset.n);renderValue()}
  else{horizon=Number(button.dataset.n);renderBubble()}
 });
}
function renderCharts(){renderValue();renderBubble()}
renderCharts();
let oldWidth=innerWidth;
window.addEventListener('resize',()=>{if(oldWidth!==innerWidth){oldWidth=innerWidth;renderCharts()}});
window.addEventListener('beforeprint',renderCharts);
window.addEventListener('afterprint',renderCharts);

(()=>{
const rows=industries; if(!rows.length||!document.getElementById('pulseRows'))return;
const q=s=>document.querySelector('#pulse '+s);
const keys=[...document.querySelectorAll('#pulse [data-key]')], buttons=[...document.querySelectorAll('#pulse [data-filter]')];
let filter='top',order='l',dir=-1;
const sample=[...new Set(['l','dw','r5'].flatMap(key=>{let a=[...rows].sort((a,b)=>b[key]-a[key]);return [a[0].n,a.at(-1).n]}).concat([...rows].filter(r=>r.l>0&&r.r5<0).sort((a,b)=>b.l-a.l).slice(0,3).map(r=>r.n)))];
function cell(x,p=2,s=''){if(x==null)return '<td>—</td>';let zero=Math.abs(x)<.5*10**(-p);return '<td class="'+(zero?'':x>0?'up':'down')+'">'+(zero?(0).toFixed(p):(x>0?'+':'')+x.toFixed(p))+s+'</td>'}
function fill(){
 const list=rows.filter(r=>filter==='top'?sample.includes(r.n):filter==='mixed'?r.l>0&&r.r5<0:filter==='gain'?r.r5>0:true).sort((a,b)=>dir*(a[order]-b[order]));

 q('#pulseRows').innerHTML=list.map(r=>'<tr><td>'+r.n+'</td>'+cell(r.r5,2,'%')+cell(r.l,Math.abs(r.l)<.005?5:2)+cell(r.dw)+'<td><span class="rtrack"><i style="width:'+r.cr+'%"></i></span><span class="rlabel">'+(r.cr==null?'—':r.cr.toFixed(1)+'%')+'</span></td>'+cell(r.dc,1)+'</tr>').join('');
 keys.forEach(b=>b.parentElement.setAttribute('aria-sort',order===b.dataset.key?(dir===1?'ascending':'descending'):'none'));
 buttons.forEach(b=>b.setAttribute('aria-pressed',String(filter===b.dataset.filter)));
}
buttons.forEach(b=>b.onclick=()=>{filter=b.dataset.filter;fill()});
keys.forEach(b=>b.onclick=()=>{dir=order===b.dataset.key?-dir:-1;order=b.dataset.key;fill()});
fill();
})();
document.querySelectorAll('table.sorttab').forEach(table=>{
const cols=table.querySelectorAll('th');
cols.forEach((th,j)=>{const button=th.querySelector('button');if(!button)return;
button.onclick=()=>{const order=th.getAttribute('aria-sort')==='descending'?1:-1;
cols.forEach(t=>t.removeAttribute('aria-sort'));th.setAttribute('aria-sort',order===1?'ascending':'descending');
const val=r=>r.cells[j].textContent.trim().replaceAll(',','').replace('−','-');
const body=table.tBodies[0];[...body.rows].sort((a,b)=>{const x=val(a),y=val(b);return order*(j>0&&!isNaN(parseFloat(x))&&!isNaN(parseFloat(y))&&!x.includes('/')?parseFloat(x)-parseFloat(y):x.localeCompare(y,'zh-CN'))}).forEach(row=>body.appendChild(row));};});});