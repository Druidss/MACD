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

export function spxRegularAt(time:number) {
  const day=Math.floor(time/DAY)*DAY, weekday=new Date(day).getUTCDay();
  const {start,end}=cashHours(day);
  return weekday!==0&&weekday!==6&&time>=start&&time<end;
}
export const cashDays=new Set<number>();

// CME's trading day starts at 18:00 New York time, so overnight bars belong to the next cash session.
const cmeSession=(t:number)=>Math.floor((t+ny.offset(t)+360*MIN)/DAY);
interface Basis { start:number; session:number; open:number; close:number }

// ES trades above the cash index by its carry (about 60 points, resetting at each quarterly roll).
// Measure it where both trade, at the first and last fully cash-covered futures bar of each day.
function measureBasis(cash:OHLCV[],es:OHLCV[],base:number){
  const closes=new Map(cash.map(b=>[b.time,b.close]));
  const days:Basis[]=[];
  for(const f of es){
    const {start,end}=cashHours(Math.floor(f.time/DAY)*DAY);
    const until=f.time+base*MIN;
    if(f.time<start||until>end) continue;
    const spot=closes.get(until-MIN);
    if(spot===undefined) continue;
    const last=days.at(-1);
    if(last?.start===start) last.close=f.close-spot;
    else days.push({start,session:cmeSession(start),open:f.close-spot,close:f.close-spot});
  }
  return days;
}

// Before the open, shift to the coming session's opening basis; after the close, keep the day's
// closing basis. Any change lands in the 17:00–18:00 maintenance break, not at a bell.
function basisAt(days:Basis[],t:number){
  let lo=0, hi=days.length;
  while(lo<hi){ const mid=(lo+hi)>>>1; if(days[mid].start<=t) lo=mid+1; else hi=mid; }
  const next=days[lo], prev=days[lo-1];
  if(next&&next.session===cmeSession(t)) return next.open;
  return prev?.close ?? next?.open ?? 0;
}

const shift=(bar:OHLCV,basis:number):OHLCV=>({...bar,open:bar.open-basis,high:bar.high-basis,low:bar.low-basis,close:bar.close-basis});

export function composeSpx(cash:OHLCV[],es:OHLCV[],minutes:number,base:number) {
  const size=minutes*MIN;
  const price:OHLCV[]=[];
  let day=-1,offset=0,start=0,end=0;
  function enter(t:number){
    const d=Math.floor(t/DAY)*DAY;
    if(day!==d){
      day=d; offset=ny.offset(d+12*3600000);
      ({start,end}=cashHours(d));
    }
  }
  function aggregate(bar:OHLCV){
    const t=bar.time;
    enter(t);
    const time=t-((t+offset+360*MIN)%DAY)%size;
    const last=price.at(-1);
    if(last?.time===time){
      last.close=bar.close;
      last.high=Math.max(last.high,bar.high);
      last.low=Math.min(last.low,bar.low);
      last.volume=(last.volume??0)+(bar.volume??0);
    }else price.push({...bar,time});
  }
  for(const s of cash)cashDays.add(Math.floor(s.time/DAY)*DAY);
  if(!es.length) throw Error('ES 暂不可用');
  const basis=measureBasis(cash,es,base);
  let i=0;
  for(const f of es){
    while(i<cash.length && cash[i].time<f.time) {
      const spot=cash[i++];
      if(spot.time>=es[0].time&&spxRegularAt(spot.time)) aggregate(spot);
    }
    enter(f.time);
    const until=f.time+base*MIN;
    // Use cash minutes in the overlapping part of a futures bar that spans the opening bell.
    const regular=cashDays.has(day)&&f.time<end&&until>start;
    if(!regular) aggregate(shift(f,basisAt(basis,f.time)));
    else {
      if(f.time<start) {
        const b=basisAt(basis,f.time);
        // With only an hourly archive, the pre-open high/low cannot be isolated.
        if(!cash[i] || cash[i].time>=until) aggregate(shift(f,b));
        else aggregate({time:f.time,open:f.open-b,high:f.open-b,low:f.open-b,close:f.open-b,volume:0});
      }
      while(i<cash.length && cash[i].time<until && cash[i].time<end) aggregate(cash[i++]);
    }
  }
  // Cash remains authoritative even if the ES feed has stopped or missed bars.
  while(i<cash.length) {
    const spot=cash[i++];
    if(spot.time>=es[0].time&&spxRegularAt(spot.time)) aggregate(spot);
  }
  return price;
}
