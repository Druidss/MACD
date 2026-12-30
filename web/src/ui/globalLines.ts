import type { ChartCell,VelaWorkspace } from '@luxalgo/vela/workspace';

type Doc=ReturnType<ChartCell['chart']['drawings']['toJSON']>;
type Line=Doc['drawings'][number];
type Layout=ReturnType<VelaWorkspace['getState']>;
const shared=(d:Line)=>d.type==='hline'||d.type==='vline';
const symbolOf=(symbol:string)=>symbol.split(':').pop()!.toUpperCase();
const keyOf=(line:Line)=>JSON.stringify([line.type,line.paneId,line.anchors,line.style,line.text,line.props,line.locked,line.visible]);
const memory=new Map<string,Line[]>();
function read(symbol:string){
  if(memory.has(symbol)) return memory.get(symbol);
  try{
    const lines=JSON.parse(localStorage.getItem('macd.lines.v1.'+symbol)??'null');
    if(Array.isArray(lines))return lines as Line[];
  }catch { /* memory-only browser */ }
}
function write(symbol:string,lines:Line[]){
  memory.set(symbol,lines);
  try {localStorage.setItem('macd.lines.v1.'+symbol,JSON.stringify(lines));}catch { /* memory-only browser */ }
}
function merge(doc:Doc,lines:Line[]):Doc{
  const drawings=doc.drawings.filter(d=>!shared(d));
  const ids=new Set(drawings.map(d=>d.id));
  const existing=new Map(doc.drawings.filter(shared).map(d=>[keyOf(d),d]));
  for(const line of lines){
    const copy=structuredClone(existing.get(keyOf(line))??line);
    delete copy.showOn;
    while(ids.has(copy.id))copy.id='line-'+crypto.randomUUID();
    ids.add(copy.id);
    drawings.push(copy);
  }
  return {...doc,drawings};
}

// Load the same levels into every slot before Vela pairs identical drawings.
export function shareSavedLines(state:Layout){
  const groups=new Map<string,Map<string,Line>>();
  for(const cell of state.charts??[]){
    if(!cell.symbol) continue;
    const symbol=symbolOf(cell.symbol);
    if(!groups.has(symbol))groups.set(symbol,new Map());
    const doc=cell.drawings as Doc|undefined;
    if(Array.isArray(doc?.drawings))for(const line of doc.drawings.filter(shared))groups.get(symbol)!.set(keyOf(line),line);
  }
  for(const cell of state.charts??[]){
    if(!cell.symbol)continue;
    const symbol=symbolOf(cell.symbol);
    const lines=read(symbol)??[...groups.get(symbol)!.values()];
    const doc=cell.drawings as Doc|undefined;
    if(lines.length||doc?.drawings?.some(shared))cell.drawings=merge(doc??{version:1,drawings:[]},lines);
  }
}

export function linkLevels(workspace:VelaWorkspace){
  let busy=false;
  function refresh(source:ChartCell,store:boolean){
    if(busy||workspace.cell(source.id)!==source)return;
    const symbol=symbolOf(source.chart.market.symbol??source.symbol);
    const doc=source.chart.drawings.toJSON();
    const lines=(!store?read(symbol):undefined)??doc.drawings.filter(shared);
    if(store || lines.length)write(symbol,lines);
    busy=true;
    try{
      let changed=false;
      for(const cell of workspace.cells()){
        if(symbolOf(cell.chart.market.symbol??cell.symbol)!==symbol)continue;
        const drawings=cell.chart.drawings, current=drawings.toJSON();
        const own=current.drawings.filter(shared);
        if(own.length===lines.length&&own.every((line,i)=>!line.showOn&&keyOf(line)===keyOf(lines[i])))continue;
        drawings.fromJSON(merge(current,lines));
        changed=true;
      }
      if(changed||workspace.sync.get('drawings')!==true)workspace.sync.set('drawings',true);
    }finally{busy=false;}
  }
  function bind(cell:ChartCell){
    const chart=cell.chart;

    const update=()=>{
      if(busy)return;
      // Linked copies emit inside the originating event. Wait until it has settled.
      const symbol=chart.market.symbol;
      queueMicrotask(()=>{if(chart.market.symbol===symbol)refresh(cell,true);});
    };
    let previous=docLines();
    function docLines(){return JSON.stringify(chart.drawings.toJSON().drawings.filter(shared).map(keyOf));}
    const changed=()=>{
      const next=docLines();
      if(previous===next)return;
      previous=next;
      update();
    };
    chart.on('drawing:created',changed);
    chart.on('drawing:edited',changed);
    chart.on('drawing:removed',changed);
    chart.on('drawing:history',changed);
    let lastSymbol=chart.market.symbol;
    chart.on('market:changed',()=>{
      if(lastSymbol!==chart.market.symbol){
        lastSymbol=chart.market.symbol;
        const symbol=symbolOf(lastSymbol??cell.symbol);
        if(!read(symbol)) memory.set(symbol,[]);
      }
      refresh(cell,false);
      previous=docLines();
    });
    chart.on('drawing:replaced',({cause})=>{
      previous=docLines();
      if(!busy && cause==='load')queueMicrotask(()=>refresh(cell,false));
    });
    queueMicrotask(()=>refresh(cell,false));
  }
  workspace.cells().forEach(bind);
  workspace.on('cell:created',({id})=>{const cell=workspace.cell(id);if(cell)bind(cell);});
  workspace.on('state:changed',()=>{
    if(workspace.sync.get('drawings')!==true) workspace.sync.set('drawings',true);
  });
}
