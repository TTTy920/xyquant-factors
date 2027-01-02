// Host-side adapter. Inject the two already-authorized XYQuant tools.
// No credentials, filesystem access, network client or external dependencies.
async function readDashboard(callTool, report) {
  const check = (ok, message) => { if (!ok) throw new Error(message); };
  const day = new Date(report + "T00:00:00Z");
  check(day.toISOString().slice(0, 10) === report, "report date");
  const start = days => new Date(+day - 86400000 * days).toISOString().slice(0, 10);
  async function request(tool, args) {
    const raw = await callTool(tool, args);
    check(raw && !raw.isError, "tool error");
    const r = raw.structuredContent ?? (Array.isArray(raw.content) ?
      JSON.parse(raw.content[0].text) : raw);
    check(r && !r.error, "tool result");
    return r;
  }
  const market = args => request("query_market_observation", args);
  const files = {}, missing = [];
  const catalog = await market({dataset:"catalog"});
  check(Array.isArray(catalog.datasets), "catalog");
  const available = new Set(catalog.datasets.map(d => d.dataset));
  const specs = {
    equity_bond_valuation: [["v", "", {items:["股债性价比2.0"]}],
      ["u","underlying",{items:["万得全A","中债10年期国债收益率","美债10年期国债收益率"]}]],
    asset_bubbles: [["b"]],
    fund_positions: [["f","positions"],["a","adjustments"]],
    financing_turnover_divergence: [["eq","equity"],["ind","equity_industry"]],
    large_orders: [["net","net"],["l","market_history"]],
    financing: [["fin","market_history"]],
    crowding: [["c","turnover_weekly",{scope:"industry"}],["hc","turnover_ma_rank",{scope:"industry"}]]
  };
  async function history(args, days, key) {
    const cross = ["a","c"].includes(key);
    const panel = ["eq","ind"].includes(key);
    const range = cross ? {} : {start:start(days),end:report};
    let offset=0, columns, total, page, rows=[];
    for (let i=0;i<128;i++) {
      page=await market({...args,...range,limit:50,offset});
      if (i===0) {columns=page.columns;total=page.total;}
      check(page.version===args.version && page.total===total &&
        JSON.stringify(page.columns)===JSON.stringify(columns) &&
        page.rows.length>0, "page mismatch");
      if (page.dataset) check(page.dataset===args.dataset, "dataset");
      rows.push(...page.rows);
      if (page.next_offset==null) break;
      check(page.next_offset>offset && i<127,"pagination");
      offset=page.next_offset;
    }
    const keys=new Set();
    for(const row of rows) {
      check(row.length===columns.length && /^\d{4}-\d\d-\d\d$/.test(row[0]) &&
        row[0]<=report && (cross || row[0]>=range.start), "row shape");
      keys.add(JSON.stringify(row.slice(0,panel||cross?2:1)));
    }
    check(keys.size===rows.length && (panel?new Set(rows.map(r=>r[0])).size:rows.length)===total,"row count");
    rows.sort((x,y)=>x[0].localeCompare(y[0]));
    const out={columns,rows,version:args.version,dataset:args.dataset};
    for(const k of ["units","unit","metric","period_start","period_end","previous_date","latest_date"]) {
      if(page[k]!=null) out[k]=page[k];
    }
    if(panel) {
      out.columns=["date","code","close"];
      const indexes=out.columns.map(c=>columns.indexOf(c));
      check(indexes.every(i=>i>=0),"close");
      out.rows=rows.map(r=>indexes.map(i=>r[i]));
    }
    if(key==="v" || key==="u") {
      check(columns.length===args.items.length+1 && columns[0]==="日期" &&
        args.items.every(c=>columns.includes(c) && page.units[c]===(c==="万得全A"?"点":"%")), "valuation fields");
      out.units=Object.fromEntries(args.items.map(c=>[c,page.units[c]]));
    }
    return out;
  }
  for(const [dataset,queries] of Object.entries(specs)) {
    let version;
    for(const [key,metric,options] of queries) {
      try {
        check(available.has(dataset), "dataset missing");
        const args={dataset,...(metric?{metric}:{}),...options};
        const latest=await market({...args,...(version?{version}:{})});
        version=version??latest.version;
        check(version && version===latest.version,"version");
        const batches=[];
        if(key==="b") {
          const names=latest.available_assets;
          check(names.length && names.length===new Set(names).size,"coverage");
          for(let i=0;i<names.length;i+=9) batches.push(["b"+i/9,{items:names.slice(i,i+9)}]);
        } else batches.push([key,{}]);
        for(const [suffix,extra] of batches) {
          const params={...args,...extra,version};
          let data=await history(params,125,key);
          if(["v","u","b"].includes(key) && data.columns.some((_,j)=>
            j>=1 && (key==="b"?(j-1)%3===0:j===1) &&
            data.rows.filter(row=>row[j]!=null).length<61)) data=await history(params,240,key);
          if(key==="b") data.available_assets=latest.available_assets;
          files["x_"+suffix]=data;
        }
      } catch { missing.push("x_"+key); }
    }
  }
  async function rotations() {
    const strategies=[], style=[];
    let version;
    for (const search of ["成长价值","大小盘"]) {
      const result=await request("query_strategy_research",{
        dataset:"strategies",search,...(version?{version}:{})});
      version=version??result.version;
      const hits=result.strategies.filter(s=>s.title===search+"轮动策略");
      check(version && result.version===version && hits.length===1,"strategy");
      const s=hits[0];
      check(/^s_[a-zA-Z0-9_-]+$/.test(s.id) && s.has_signals===true && s.has_holdings===true,
        "rotation tables");
      const detail=await request("query_strategy_research",{
        dataset:"strategies",strategy_id:s.id,version,sections:["signals","holdings"]});
      check(detail.version===version && detail.strategy_id===s.id && detail.title===s.title,"strategy detail");
      const {signals,holdings}=detail;
      const rows=signals.rows.slice().reverse(), hold=holdings.rows[0];
      check(rows.length===2 && rows[0][0]<rows[1][0] && rows[1][0]<=report &&
        holdings.rows.length===1 && hold[0]<=rows[1][0],"rotation dates");
      strategies.push({id:s.id,title:s.title,has_holdings:true,has_signals:true});
      style.push([signals.columns,rows,hold,holdings.columns]);
    }
    return {strategies,style};
  }
  for (let attempt=0;attempt<2;attempt++) {
    try {
      return {schema:1,report,files,...await rotations(),missing};
    } catch {
      if (attempt===1) missing.push("style");
    }
  }
  return {schema:1,report,files,strategies:[],style:[],missing};
}
// Optional CommonJS bridge for a connected MCP client, no secondary sign-in.
async function saveMarket(client, runDir, report) {
  const path = require("node:path");
  const fs = require("node:fs/promises");
  const data = await readDashboard((name, args) => client.callTool({name, arguments:args}), report);
  await fs.mkdir(runDir, {recursive:true});
  await fs.writeFile(path.join(runDir,"market.json"), JSON.stringify(data),
                     {flag:"wx",mode:0o600,encoding:"utf8"});
  return data.missing;
}
if (typeof module !== "undefined" && module.exports) module.exports = {readDashboard, saveMarket};
