const symbols = new Map([['SPX','^GSPC'],['NQ','NQ=F'],['ES','ES=F']]);
const ranges = new Map([['1m','7d'],['5m','60d'],['1h','730d'],['1d','10y']]);
async function quotes(url, env) {
  const symbol = symbols.get(url.searchParams.get('symbol'));
  const interval = url.searchParams.get('interval');
  const range = ranges.get(interval);
  if (!symbol || !range) return new Response('Unsupported market', {status:400});
  const key = 'market/v1/'+symbol+'/'+interval;
  const cached = await env.BUCKET.get(key);
  const headers = {'Content-Type':'application/json','Cache-Control':'private, no-store'};
  if (cached && Date.now()-cached.uploaded.getTime()<25000) return new Response(cached.body,{headers});
  try {
    const endpoint = 'https://query1.finance.yahoo.com/v8/finance/chart/'+encodeURIComponent(symbol)+'?range='+range+'&interval='+interval;
    const abort = new AbortController();
    const timer = setTimeout(()=>abort.abort(),10000);
    let result;
    try {
      const response = await fetch(endpoint,{headers:{Accept:'application/json','User-Agent':'Mozilla/5.0'},signal:abort.signal});
      if(!response.ok) throw Error('Yahoo HTTP '+response.status);
      result = (await response.json()).chart.result[0];
    } finally { clearTimeout(timer); }
    if(result.meta.symbol!==symbol) throw Error('Wrong instrument');
    const q=result.indicators.quote[0], bars=[];
    for(const [i,t] of result.timestamp.entries()){
      const prices=[q.open[i],q.high[i],q.low[i],q.close[i]];
      if(!Number.isFinite(t)||!prices.every(p=>Number.isFinite(p)&&p>0)) continue;
      bars.push([t*1000,...prices,q.volume?.[i]??0]);
    }
    if(!bars.length) throw Error('Empty feed');
    // Accumulate closed SPX minutes after the bundled archive rolls out of the Yahoo window.
    if(symbol==='^GSPC' && interval==='1m' && cached){
      const old=await new Response(cached.body).json();
      if(old) {
        const merged=new Map();
        for(const row of [...old.bars,...bars]) if(row[0]%60000===0) merged.set(row[0],row);
        bars.length=0;
        for(const row of merged.values()) bars.push(row);
        bars.sort((a,b)=>a[0]-b[0]);
      }
    }
    const body=JSON.stringify({bars,asOf:result.meta.regularMarketTime*1000||bars.at(-1)[0],checked:Date.now()});
    await env.BUCKET.put(key,body).catch(e=>console.warn(String(e)));
    return new Response(body,{headers});
  } catch(e) {
    console.warn(symbol,interval,String(e));
    if(cached) return new Response(cached.bodyUsed ? (await env.BUCKET.get(key)).body : cached.body,{headers:{...headers,'X-Stale':'1'}});
    return Response.json({error:'Yahoo unavailable'},{status:503});
  }
}
export default {
  async fetch(request,env){
    const url=new URL(request.url);
    if(url.pathname==='/api/layouts') return layouts(request,url,env);
    if(url.pathname==='/api/market') return quotes(url,env);
    return env.ASSETS.fetch(request);
  }
};
async function layouts(request,url,env){
  const reply=(value,status=200)=>Response.json(value,{status,headers:{'Cache-Control':'private, no-store'}});
  if(request.headers.get('X-Layout')!=='1') return reply(null,403);
  const name=(url.searchParams.get('name')||'').trim();
  const prefix='layouts/v1/';
  if(request.method==='GET'&&!name){
    const names=[];
    let cursor;
    do{
      const result=await env.BUCKET.list({prefix,cursor});
      for(const obj of result.objects) names.push(decodeURIComponent(obj.key.slice(prefix.length)));
      cursor=result.truncated?result.cursor:undefined;
    }while(cursor);
    return reply(names);
  }
  if(!name||name.length>48)return reply(null,400);
  const key=prefix+encodeURIComponent(name);
  if(request.method==='GET'){
    const obj=await env.BUCKET.get(key);
    return obj?reply(await obj.json()):reply(null,404);
  }
  if(request.method==='DELETE'){await env.BUCKET.delete(key);return reply(true);}
  if(request.method!=='PUT')return reply(null,405);
  const body=await request.text();
  if(body.length>4000000)return reply(null,413);
  let state;
  try {state=JSON.parse(body);}catch{return reply(null,400);}
  if(state?.version!==1||!Array.isArray(state.charts))return reply(null,400);
  await env.BUCKET.put(key,body);
  return reply(true);
}
