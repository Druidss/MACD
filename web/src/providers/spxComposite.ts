import type { OHLCV } from '@luxalgo/vela';
import { chartClock, DAY } from '../ui/chartClock.ts';

const ny=chartClock('America/New_York');
const MIN=60000;
const earlyClose=new Set(['2024-07-03','2024-11-29','2024-12-24','2025-07-03','2025-11-28','2025-12-24','2026-11-27','2026-12-24']);
export function cashHours(day:number){
  const start=day+570*MIN-ny.offset(day+16*3600000);
  const half=earlyClose.has(new Date(day).toISOString().slice(0,10));
  return {start,end:start+(half?210:390)*MIN};
}

export const esByFrame=new Map<string,Map<number,OHLCV>>();
export const cashDays=new Set<number>();

export function composeSpx(cash:OHLCV[],es:OHLCV[],minutes:number,base:number) {
  const size=minutes*MIN;
  const price:OHLCV[]=[], futures:OHLCV[]=[];
  let day=-1,offset=0,start=0,end=0;
  function aggregate(target:OHLCV[],bar:OHLCV){
    const t=bar.time;
    const d=Math.floor(t/DAY)*DAY;
    if(day!==d){
      day=d; offset=ny.offset(d+12*3600000);
      ({start,end}=cashHours(d));
    }
    const time=t-((t+offset+360*MIN)%DAY)%size;
    const last=target.at(-1);
    if(last?.time===time){
      last.close=bar.close;
      last.high=Math.max(last.high,bar.high);
      last.low=Math.min(last.low,bar.low);
      last.volume=(last.volume??0)+(bar.volume??0);
    }else target.push({...bar,time});
  }
  for(const s of cash)cashDays.add(Math.floor(s.time/DAY)*DAY);
  if(!es.length) throw Error('ES 暂不可用');
  let i=0;
  for(const f of es){
    aggregate(futures,f);
    while(i<cash.length && cash[i].time<f.time) i++;
    const until=f.time+base*MIN;
    // Keep an hourly future as one MACD input, but use cash minutes in the
    // overlapping part of a 09:00–10:00 candle.
    const regular=cashDays.has(day)&&f.time<end&&until>start;
    if(!regular) aggregate(price,f);
    else {
      if(f.time<start) {
        // With only an hourly archive, the pre-open high/low cannot be isolated.
        if(!cash[i] || cash[i].time>=until) aggregate(price,f);
        else aggregate(price,{time:f.time,open:f.open,high:f.open,low:f.open,close:f.open,volume:0});
      }
      while(i<cash.length && cash[i].time<until && cash[i].time<end) aggregate(price,cash[i++]);
    }
  }
  return {price,futures};
}
