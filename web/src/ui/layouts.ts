import { shareSavedLines } from './globalLines.ts';
import { applyPendingFiveGeometry, layoutRequest as request, saveLayout } from './fiveGeometry.ts';
import type { VelaWorkspace } from '@luxalgo/vela/workspace';

type Layout = ReturnType<VelaWorkspace['getState']>;
export const SINGLE_NAME='单图';
export function singleLayoutState(base:Layout):Layout {
  const active=base.charts?.find(c=>c.id===base.activeCellId)??base.charts?.[0];
  return {...structuredClone(base),layout:'1',activeCellId:active?.id??'c1',
    charts:active?[structuredClone(active)]:[]};
}
export function prepareLayout(state:Layout) {
  state.timezone='Europe/Berlin';
  // Saved cloud and device states may still contain deprecated second intervals.
  if(state.timeframeFavorites){
    state.timeframeFavorites=state.timeframeFavorites.filter(tf=>!/^\d*S$/i.test(tf));
    if(!state.ext?.tvMinuteFramesMigrated&&!state.timeframeFavorites.includes('20'))
      state.timeframeFavorites.push('20');
  }
  state.ext={...state.ext,tvMinuteFramesMigrated:true};
  state.sync={...state.sync,drawings:true};
  for(const cell of state.charts??[]){
    if(/^\d*S$/i.test(cell.timeframe??'')) cell.timeframe='1';
    // ES is folded into the rolling SPX. Its lines sit about one basis (~60 points) above SPX, so they are dropped.
    if(/(^|:)(ES1!|ES=F|ES)$/i.test(cell.symbol??'')){
      cell.symbol='CBOE:SPX';
      delete cell.drawings;
    }
    if(/(^|:)(ETHUSDT|SOLUSDT|BNBUSDT|SPYBUSDT|SPY)$/i.test(cell.symbol??'')){
      cell.symbol='BTC:BTCUSDT';
      delete cell.drawings;
    }
    const doc=cell.drawings as {drawings?:{showOn?:string[]}[]} | undefined;
    if(Array.isArray(doc?.drawings)) for(const item of doc.drawings) delete item.showOn;
  }
  applyPendingFiveGeometry(state);
  shareSavedLines(state);
}

export function mountLayouts(root: HTMLElement, workspace:VelaWorkspace) {
  if(!root) return;
  root.innerHTML=`<h4>我的布局 · 云端保存</h4>
    <div class="layout-controls layout-single-controls">
      <button class="tv-btn-secondary" data-single>单图</button>
      <button class="tv-btn-primary" data-store-single>保存当前单图</button>
    </div>
    <div class="layout-controls">
      <button class="tv-btn-secondary" data-five="BTC">BTC 五格</button>
      <button class="tv-btn-secondary" data-five="SPX">SPX 五格</button>
      <button class="tv-btn-primary" data-store-five>保存当前五格</button>
    </div>
    <div class="layout-controls"><input maxlength="48" aria-label="布局名称" placeholder="新布局名称，如 BTC 短线"><button class="tv-btn-primary" data-save>另存为新布局</button></div><div class="layout-controls">
    <select aria-label="已保存布局"></select><button class="tv-btn-secondary" data-open>打开布局</button><button class="tv-btn-secondary" data-update>更新选中布局</button><button class="tv-btn-secondary" data-delete>删除</button></div>
    <div class="tv-info-line" role="status">正在读取布局…</div>`;
  const input=root.querySelector('input')!, select=root.querySelector('select')!, status=root.querySelector<HTMLElement>('[role=status]')!;
  async function run(task:()=>Promise<void>){
    const buttons=root.querySelectorAll('button');
    buttons.forEach(b=>b.disabled=true);
    try { await task(); } catch {status.textContent='云端操作失败，请检查网络后重试。';}
    finally { buttons.forEach(b=>b.disabled=false); }
  }
  async function list(current=''){
    const names:string[]=await request('GET');
    select.replaceChildren(new Option('选择已保存的布局',''),...names.map(name=>new Option(name,name)));
    if(current) select.value=current;
    const single=root.querySelector<HTMLButtonElement>('[data-single]')!;
    single.title=names.includes(SINGLE_NAME)?'恢复已保存的单图布局':'打开当前选中图的单图视图';
    single.classList.toggle('has-layout',names.includes(SINGLE_NAME));
    for(const key of ['BTC','SPX']){
      const button=root.querySelector<HTMLButtonElement>('[data-five="'+key+'"]')!;
      button.title=names.includes(presetName(key))?'恢复已保存的五格视图':'打开默认五格视图';
      button.classList.toggle('has-layout',names.includes(presetName(key)));
    }
    status.textContent=names.length?'绿色圆点表示已保存。单图和五格分别保存，保留周期、分屏、指标和画线。':'打开单图或五格后可分别云端保存。拖动五格分屏或MACD高度会自动保存。';
  }
  const symbols={BTC:'BTC:BTCUSDT',SPX:'CBOE:SPX'} as const;
  const presetName=(key:string)=>key+' · 五格';
  for(const key of ['BTC','SPX'] as const){
    root.querySelector('[data-five="'+key+'"]')!.addEventListener('click',()=>void run(async()=>{
      const name=presetName(key);
      const names:string[]=await request('GET');
      let state:Layout;
      if(names.includes(name)) state=await request('GET',name);
      else {
        const base=workspace.getState();
        const seed=base.charts?.find(c=>c.id===workspace.active.id);
        state={...base,layout:'five-replay',activeCellId:'c1',sync:{...base.sync,drawings:true,timeframe:false,symbol:true},
          charts:['6D','1D','720','360','180'].map((timeframe,i)=>({
            id:'c'+(i+1),symbol:symbols[key],timeframe,bars:2000,
            drawings:{version:1,drawings:[]},
            indicators:seed?.indicators?structuredClone(seed.indicators):undefined,
          }))};
      }
      prepareLayout(state);
      workspace.applyState(state);
      input.value='';
      select.value=names.includes(name)?name:'';
      status.textContent=name+' 已打开，拖动分屏或MACD高度会自动保存。';
    }));
  }
  root.querySelector('[data-single]')!.addEventListener('click',()=>{
    // Immediately leave a multichart grid even when the network is unavailable.
    workspace.setLayout('1');
    void run(async()=>{
      const names:string[]=await request('GET');
      if(names.includes(SINGLE_NAME)){
        const state=singleLayoutState(await request('GET',SINGLE_NAME));
        prepareLayout(state);
        workspace.applyState(state);
        select.value=SINGLE_NAME;
        status.textContent='已恢复云端单图布局。';
      }else {
        status.textContent='单图已打开，点击「保存当前单图」保存。';
      }
      input.value='';
    });
  });
  root.querySelector('[data-store-single]')!.addEventListener('click',()=>void run(async()=>{
    if(workspace.cells().length!==1){status.textContent='请先点击「单图」';return;}
    await saveLayout(SINGLE_NAME,singleLayoutState(workspace.getState()));
    input.value='';
    await list(SINGLE_NAME);status.textContent='已独立保存「单图」，五格配置不变。';
  }));
  async function saveFive(){
    const cells=workspace.cells();
    const key=(['BTC','SPX'] as const).find(k=>cells.length===5&&cells.every(c=>(c.chart.market.symbol??c.symbol).split(':').pop()===symbols[k].split(':').pop()));
    if(!key){ status.textContent='请先打开 BTC 或 SPX 五格，五张图须为同一品种。';return; }
    const name=presetName(key);
    const state=workspace.getState();
    state.charts=state.charts?.filter(chart=>cells.some(c=>c.id===chart.id));
    await saveLayout(name,state);
    input.value='';
    await list(name);status.textContent='已单独保存「'+name+'」';
  }
  root.querySelector('[data-store-five]')!.addEventListener('click',()=>void run(saveFive));
  root.querySelector('button[data-save]')!.addEventListener('click',()=>void run(async()=>{
    const name=input.value.trim();
    if(!name){input.focus();status.textContent='请填写新布局名称';return;}
    const names:string[]=await request('GET');
    if(names.includes(name)||name===SINGLE_NAME||Object.keys(symbols).some(k=>presetName(k)===name)){
      status.textContent='该名称已使用，请换一个名字或选择已有布局更新。';return;
    }
    await saveLayout(name,workspace.getState());
    input.value='';
    await list(name);status.textContent='已另存为「'+name+'」';
  }));
  root.querySelector('[data-update]')!.addEventListener('click',()=>void run(async()=>{
    const name=select.value;
    if(!name){status.textContent='请先选择要更新的布局';return;}
    if(name===SINGLE_NAME){status.textContent='固定单图请使用「保存当前单图」。';return;}
    if(Object.keys(symbols).some(k=>presetName(k)===name)){
      status.textContent='固定五格请使用「保存当前五格」，按图表品种自动归档。';return;
    }
    if(!confirm('用当前视图覆盖「'+name+'」？'))return;
    await saveLayout(name,workspace.getState());
    status.textContent='已更新「'+name+'」';
  }));
  root.querySelector('[data-open]')!.addEventListener('click',()=>void run(async()=>{
    if(!select.value || !confirm('恢复布局将替换当前视图，是否继续？'))return;
    const state=await request('GET',select.value);
    prepareLayout(state);workspace.applyState(state);
    workspace.toast('布局已恢复','success');
  }));
  root.querySelector('[data-delete]')!.addEventListener('click',()=>void run(async()=>{
    if(!select.value||!confirm('删除云端布局「'+select.value+'」？'))return;
    await request('DELETE',select.value);input.value='';await list();
  }));
  void run(()=>list());
}
