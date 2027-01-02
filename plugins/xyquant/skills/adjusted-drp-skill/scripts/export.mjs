// 将 run.py 的离线结果合并为三个工作表。参数为结果目录、可选的 artifact_tool.mjs 路径。
import {pathToFileURL} from 'node:url'
import {join,resolve} from 'node:path'
import {access} from 'node:fs/promises'
import {homedir} from 'node:os'
const dir=resolve(process.argv[2] || '股债性价比2.0结果')
const runtime=process.argv[3] || join(homedir(),'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/@oai/artifact-tool/dist/artifact_tool.mjs')
const moduleName=await access(runtime).then(()=>pathToFileURL(runtime).href,()=>'@oai/artifact-tool')
const {Workbook,SpreadsheetFile}=await import(moduleName)
const chunks=[]
for await (const chunk of process.stdin) chunks.push(chunk)
const data=JSON.parse(Buffer.concat(chunks).toString('utf8'))
const book=Workbook.create()
for (const name of ['净值','全样本业绩表现','分年度收益']) {
  const s=book.worksheets.add(name), rows=data[name], last=rows.length
  if(name==='净值') for(const row of rows.slice(1)) row[0]=Date.parse(row[0]+'T00:00:00Z')/86400000+25569
  s.getRange('A1:C'+last).values=rows
  s.getRange('A1:C1').format.columnWidth=22
  if(name==='净值'){
    s.getRange('A2:A'+last).setNumberFormat('yyyy-mm-dd')
    s.getRange('B2:C'+last).setNumberFormat('0.000000')
  }else if(name==='分年度收益'){
    s.getRange('B2:C'+last).setNumberFormat('0.00%')
  }else{
    for (let i=1;i<last;i++){
      const pct=['年化收益率','年化波动率','最大回撤'].includes(rows[i][0])
      s.getRange('B'+(i+1)+':C'+(i+1)).setNumberFormat(pct?'0.00%':'0.00')
    }
  }
}
const dest=join(dir,'股债性价比2.0回测结果.xlsx')
await (await SpreadsheetFile.exportXlsx(book)).save(dest)
