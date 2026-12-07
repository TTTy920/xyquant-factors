const historyRows = JSON.parse(document.getElementById('observations').textContent);
const dates = historyRows.map(row => row[0]);
const thresholdPct = Number(document.body.dataset.threshold) * 100;
const colors = ['#203e60', '#b33c32', '#19706b'];
const labels = ['收盘价', '正向置信度', '负向置信度'];
const charts = [];

function draw(chart, rows, episode) {
  const days = rows.map(row => row[0]);
  const series = labels.map((name, i) => ({
    name, type: 'line', xAxisIndex: i, yAxisIndex: i, showSymbol: false,
    lineStyle: {width: i === 0 ? 1.6 : 1.2},
    areaStyle: i ? {opacity: .2} : undefined,
    data: rows.map(row => row[i + 1] == null ? null : row[i + 1] * (i ? 100 : 1)),
    markLine: i ? {silent:true, symbol:'none', label:{show:false},
      lineStyle:{color:'#65788b',type:'dashed'}, data:[{yAxis:thresholdPct}]} : undefined
  }));
  if (episode) {
    series[0].markArea = {silent:true, itemStyle:{color:'rgba(231,178,73,.22)'},
      data:[[{xAxis:episode.start},{xAxis:episode.end}]]};
    series[0].markLine = {symbol:'none', silent:true, lineStyle:{color:'#805b1a'},
      label:{formatter:'峰值日',position:'insideEndBottom'},data:[{xAxis:episode.peak}]};
  }
  chart.setOption({
    animation:false, color:colors, grid:[{top:36,height:'32%'},{top:'49%',height:'12%'},{top:'69%',height:'12%'}]
      .map(grid=>({...grid,left:65,right:24})),
    axisPointer:{link:[{xAxisIndex:'all'}]},
    tooltip:{trigger:'axis', confine:true, formatter: params => {
      const index = params[0]?.dataIndex;
      if (index == null) return '';
      const row = rows[index];
      return [row[0], ...labels.map((label,i) => label+'　'+(row[i+1] == null ? '—' :
        i ? (row[i+1]*100).toFixed(2)+'%' : row[i+1].toLocaleString('zh-CN',{maximumFractionDigits:4})))].join('<br>');
    }},
    xAxis:labels.map((_,i)=>({type:'category',gridIndex:i,data:days,boundaryGap:false,
      axisLabel:{show:i===2,hideOverlap:true},axisTick:{show:false}})),
    yAxis:labels.map((name,i)=>({type:'value',gridIndex:i,name,scale:i===0,min:i?0:undefined,
      axisLabel:{formatter:i?'{value}%':undefined},splitNumber:i?2:4,
      splitLine:{lineStyle:{color:'#e6edf1'}}})),
    dataZoom:[{type:'inside',xAxisIndex:[0,1,2],filterMode:'filter'},
      {type:'slider',xAxisIndex:[0,1,2],bottom:8,height:22,brushSelect:false}],
    series
  },true);
}

function createChart(id) {
  const chart = echarts.init(document.getElementById(id));
  charts.push(chart);
  return chart;
}
draw(createChart('history-chart'), historyRows);
draw(createChart('recent-chart'), historyRows.slice(-250));
const picker = document.getElementById('case-picker');
if (picker) {
  const chart = createChart('case-chart');
  function showCase() {
    const episode = picker.selectedOptions[0].dataset;
    const first = Math.max(0, dates.indexOf(episode.start)-60);
    const last = dates.indexOf(episode.end)+61;
    draw(chart, historyRows.slice(first,last), episode);
  }
  picker.addEventListener('change',showCase);
  showCase();
}
document.body.classList.add('live');
const resizeCharts = () => charts.forEach(chart => chart.resize());
resizeCharts();
window.addEventListener('resize', resizeCharts);
