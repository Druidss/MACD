import type { VelaWorkspace } from '@luxalgo/vela/workspace';

export const FIVE_LAYOUT = 'five-replay';
export const PANE_HEIGHTS_KEY = 'macd.paneHeights';
type Layout = ReturnType<VelaWorkspace['getState']>;
export type FiveName = 'BTC · 五格' | 'SPX · 五格';
type Tracks = NonNullable<Layout['trackSizes']>[string];
export interface FiveGeometry { tracks?: Tracks; panes: Record<string, unknown> }
const tick = (s?:string) => s?.split(':').pop()?.toUpperCase();

export function fiveName(layout: string, cells: readonly {symbol?:string}[]): FiveName | undefined {
  if (layout !== FIVE_LAYOUT || cells.length !== 5) return;
  if (cells.every(c=>tick(c.symbol)==='BTCUSDT')) return 'BTC · 五格';
  if (cells.every(c=>tick(c.symbol)==='SPX')) return 'SPX · 五格';
}

export function geometryOf(state: Layout, liveIds?: readonly string[]): FiveGeometry {
  const panes: Record<string,unknown> = {};
  for (const cell of state.charts ?? []) {
    if (liveIds && !liveIds.includes(cell.id)) continue;
    if (cell.ext?.[PANE_HEIGHTS_KEY] !== undefined) panes[cell.id] = structuredClone(cell.ext[PANE_HEIGHTS_KEY]);
  }
  const tracks=state.trackSizes?.[FIVE_LAYOUT];
  return { ...(tracks ? {tracks:structuredClone(tracks)} : {}), panes };
}

// A resize never overwrites a saved layout's indicators, drawings, timeframes or other grid sizes.
export function mergeFiveGeometry(base: Layout, geometry: FiveGeometry): Layout {
  const next=structuredClone(base);
  if (next.layout!==FIVE_LAYOUT) return next;
  if (geometry.tracks) next.trackSizes={...next.trackSizes,[FIVE_LAYOUT]:structuredClone(geometry.tracks)};
  for (const cell of next.charts??[]) {
    if (Object.hasOwn(geometry.panes,cell.id)) cell.ext={...cell.ext,[PANE_HEIGHTS_KEY]:structuredClone(geometry.panes[cell.id])};
  }
  return next;
}
export function geometrySignature(g: FiveGeometry): string {
  return JSON.stringify(g, (_key,value) => typeof value==='number' ? Math.round(value*1e6)/1e6 : value);
}

const cacheKey=(name:FiveName)=>'macd.five.pending-geometry.v1.'+name;
function pendingGeometry(name:FiveName):FiveGeometry|undefined {
  try {const g=JSON.parse(localStorage.getItem(cacheKey(name))??'null'); return g&&typeof g.panes==='object' ? g : undefined;} catch {return undefined;}
}
export function applyPendingFiveGeometry(state:Layout):void {
  const name=fiveName(state.layout,(state.charts??[]).slice(0,5));
  const pending=name&&pendingGeometry(name);
  if(pending) Object.assign(state,mergeFiveGeometry(state,pending));
}

export async function layoutRequest(method:string,name='',state?:Layout):Promise<any> {
  const res=await fetch('/api/layouts?name='+encodeURIComponent(name),{method,cache:'no-store',headers:{'X-Layout':'1','Content-Type':'application/json'},body:state?JSON.stringify(state):undefined});
  if(!res.ok) throw Object.assign(Error('HTTP '+res.status),{status:res.status});
  return res.json();
}
const writes=new Map<string,Promise<unknown>>();
export function queueLayoutWrite<T>(name:string,work:()=>Promise<T>):Promise<T> {
  const task=(writes.get(name)??Promise.resolve()).catch(()=>{}).then(work);
  writes.set(name,task);
  void task.finally(()=>{if(writes.get(name)===task)writes.delete(name);}).catch(()=>{});
  return task;
}
export function saveLayout(name:string,state:Layout):Promise<unknown> {
  return queueLayoutWrite(name,async()=>{
    const result=await layoutRequest('PUT',name,state);
    if(name==='BTC · 五格'||name==='SPX · 五格') {
      try {const pending=pendingGeometry(name);if(pending&&geometrySignature(pending)===geometrySignature(geometryOf(state)))localStorage.removeItem(cacheKey(name));} catch { /* optional cache */ }
    }
    return result;
  });
}
export function persistFiveGeometry(name:FiveName,state:Layout,geometry:FiveGeometry):Promise<unknown> {
  return queueLayoutWrite(name,async()=>{
    let base:Layout;
    try {base=await layoutRequest('GET',name);} catch(e){
      if((e as {status?:number}).status!==404)throw e;
      base=state;
    }
    if(base.layout!==FIVE_LAYOUT)throw Error('Not a five-panel layout');
    const result=await layoutRequest('PUT',name,mergeFiveGeometry(base,geometry));
    try {
      const pending=pendingGeometry(name);
      if(pending&&geometrySignature(pending)===geometrySignature(geometry))localStorage.removeItem(cacheKey(name));
    }catch { /* optional cache */ }
    return result;
  });
}
export function mountFiveHeightAutosave(workspace:VelaWorkspace):void {
  type Snapshot={name:FiveName;state:Layout;geometry:FiveGeometry;signature:string};
  function read():Snapshot|undefined {
    const cells=workspace.cells();
    const name=fiveName(workspace.layout.id,cells.map(c=>({symbol:c.chart.market.symbol??c.symbol})));
    if(!name)return;
    const state=workspace.getState();
    const ids=cells.map(c=>c.id);
    state.charts=state.charts?.filter(c=>ids.includes(c.id));
    const geometry=geometryOf(state,ids);
    return {name,state,geometry,signature:geometrySignature(geometry)};
  }
  let baseline:Snapshot|undefined;
  let timer:number|undefined;
  const queued=new Map<FiveName,Snapshot>();
  function save(before:Snapshot|undefined){
    const after=read();
    if(!before||!after||before.name!==after.name||before.signature===after.signature)return;
    const {name,geometry,signature}=after;
    try {localStorage.setItem(cacheKey(name),JSON.stringify(geometry));} catch { /* browser workspace is still persisted by Vela */ }
    queued.set(name,after);
    window.clearTimeout(timer);
    timer=window.setTimeout(flush,250);
    function flush(){
      const entries=[...queued.values()];queued.clear();
      for(const entry of entries) void persistFiveGeometry(entry.name,entry.state,entry.geometry)
        .then(()=>workspace.toast(entry.name+' 高度已自动保存','success',1400))
        .catch(()=>workspace.toast(entry.name+' 高度已保留在本机，云端暂未同步','info',2800));
    }
  }
  // Capture before the chart library processes the drag. Vela emits pane:changed at
  // the end, not during the separator drag; grid tracks update through the same gesture.
  workspace.root.addEventListener('pointerdown',e=>{if(e.isPrimary && (e.button===0||e.pointerType==='touch'))baseline=read();},true);
  window.addEventListener('pointerup',()=>{const before=baseline;baseline=undefined;window.setTimeout(()=>save(before),0);},true);
  window.addEventListener('pointercancel',()=>{baseline=undefined;},true);
  workspace.root.addEventListener('dblclick',()=>{const before=read();window.setTimeout(()=>save(before),0);},true);
}
