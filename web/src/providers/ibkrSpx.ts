import type { OHLCV } from '@luxalgo/vela';

export const SPX_TIMEFRAMES = ['1','2','3','5','8','10','15','20','30','45','90','60','120','180','240','360','480','720','960','1080','1D','2D','3D','4D','5D','6D','7D','8D','10D','15D','30D','60D','1W','1M'];
export function isLocalSpxAvailable() {
  return typeof location !== 'undefined' && !new URLSearchParams(location.search).has('cloud') && ['localhost','127.0.0.1'].includes(location.hostname);
}
export function isSpx(ticker: string) { return ticker.toUpperCase() === 'SPX'; }
interface GatewayResult {
  symbol: string; exchange: string; source: string; fetchedAt: string;
  stale: boolean; error?: string; quoteMode?: string; lastQuote?: number; bars: OHLCV[];
}
const requests = new Map<string,{ at: number; result: Promise<GatewayResult> }>();
export function getSpxBars(tf: string): Promise<GatewayResult> {
  if (!isLocalSpxAvailable()) return Promise.reject(new Error('SPX Gateway is local-only'));
  if (!SPX_TIMEFRAMES.includes(tf)) return Promise.reject(new Error('Unsupported SPX timeframe'));
  const current=requests.get(tf);
  if(current && Date.now()-current.at<15000) return current.result;
  const result=fetch('/api/ibkr/bars?timeframe='+encodeURIComponent(tf),{cache:'no-store'})
    .then(async response=>{
      const data=await response.json() as GatewayResult & {error?: string};
      if(!response.ok || data.symbol!=='SPX' || !Array.isArray(data.bars))
        throw new Error(data.error || 'SPX Gateway unavailable');
      return data;
    }).catch(error=>{requests.delete(tf);throw error});
  requests.set(tf,{at:Date.now(),result});
  return result;
}
