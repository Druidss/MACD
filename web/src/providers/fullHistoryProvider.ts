import { composeSpx, esByFrame } from './spxComposite.ts';
import { DataUnavailableError, timeframeToMs } from '@luxalgo/vela';
import type { BarRange, DataProvider, OHLCV, SymbolDescriptor, SymbolInfo } from '@luxalgo/vela';
import { chartClock, DAY, germanTime } from '../ui/chartClock.ts';
import { getSpxBars, isSpx, isLocalSpxAvailable, SPX_TIMEFRAMES } from './ibkrSpx.ts';

interface Coverage {
  bars: number;
  startUtc: string;
  endUtc: string;
  updatedAt?: string;
}

interface ArchiveFrame extends Coverage {
  file: string;
  gzip: boolean;
  bytes: number;
  provenance?: Array<{ range: string; source: string }>;
}

export interface DatasetManifest {
  updatedAt: string;
  format: string;
  btc: {
    symbol: string;
    genesisUtc: string;
    preMarketZeroDays: number;
    timeframes: Record<string, ArchiveFrame>;
  };
  nq: {
    symbol: string;
    note: string;
    timeframes: Record<string, ArchiveFrame>;
  };
  es?: {
    symbol: string;
    note: string;
    timeframes: Record<string, ArchiveFrame>;
  };
  xau?: {
    symbol: string;
    note: string;
    dailyFrom: string;
    quote?: { bid: number; ask: number; time: string };
    timeframes: { '5': Coverage & { parts: ArchiveFrame[] }; '60': ArchiveFrame; '1D': ArchiveFrame };
  };
}

const BINANCE_REST = 'https://data-api.binance.vision/api/v3/klines';
const BINANCE_WS_HOSTS = [
  'wss://data-stream.binance.vision/ws',
  'wss://stream.binance.com:9443/ws',
];

// Binance's tokenized US ETFs trade 24/7 against USDT. Their 1m history starts mid-2026 and
// many minutes have no trade, so those bars are flat. Prices track the ETF, not an exchange print.
const BINANCE_TOKENIZED: Record<string, string> = {
  QQQBUSDT: 'QQQ 纳指 100 ETF · 币安代币化 · 24/7 · 2026-06-30 起',
};

export const TIMEFRAMES = [
  '1S', '5S', '10S', '15S', '30S',
  '1', '2', '3', '5', '8', '10', '15', '30', '45', '90',
  '60', '120', '180', '240', '360', '480', '720', '960', '1080',
  '1D', '2D', '3D', '4D', '5D', '6D', '7D', '8D', '10D', '15D', '30D', '60D',
  '1W', '1M',
];

const BTC_ARCHIVE_TIMEFRAMES = TIMEFRAMES.filter((tf) => Number(tf) % 60 === 0 || /[DWM]$/.test(tf));
const NQ_MINUTE_BASES = ['60', '15', '5', '2', '1'];
const XAU_TIMEFRAMES = TIMEFRAMES.filter(tf => /[DWM]$/.test(tf) || Number(tf) % 5 === 0);

const BINANCE_INTERVAL_MAP: Record<string, string> = {
  '1S': '1s',
  '1': '1m',
  '3': '3m',
  '5': '5m',
  '15': '15m',
  '30': '30m',
  '60': '1h',
  '120': '2h',
  '240': '4h',
  '360': '6h',
  '480': '8h',
  '720': '12h',
  '1D': '1d',
  '1W': '1w',
  '1M': '1M',
};

const BINANCE_MINUTES = Object.keys(BINANCE_INTERVAL_MAP)
  .map(Number)
  .filter(Number.isFinite)
  .sort((a, b) => b - a);

export function normalizeTimeframe(tf: string): string {
  const s = tf.trim();
  const intraday = /^(\d+)(m|h|H)?$/.exec(s);
  if (intraday) {
    const minutes = Number(intraday[1]) * (intraday[2]?.toLowerCase() === 'h' ? 60 : 1);
    return minutes % 1440 === 0 ? `${minutes / 1440}D` : String(minutes);
  }
  const upper = s.toUpperCase();
  return /^[SDWM]$/.test(upper) ? `1${upper}` : upper;
}

export function timeframeLabel(tf: string): string {
  const norm = normalizeTimeframe(tf);
  if (/^\d+$/.test(norm)) {
    const minutes = Number(norm);
    return minutes % 60 === 0 ? `${minutes / 60}h` : `${minutes}m`;
  }
  return norm.endsWith('M') ? norm : norm.toLowerCase();
}

export function bucketStartUtc(timeMs: number, tf: string, step: number): number {
  if (tf === '1W') {
    const d = new Date(timeMs);
    const day = d.getUTCDay(); // 0=Sun, 1=Mon
    const diffToMon = (day + 6) % 7;
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - diffToMon);
  }
  if (tf === '1M') {
    const d = new Date(timeMs);
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1);
  }
  return Math.floor(timeMs / step) * step;
}

const ny = chartClock('America/New_York');
const HOUR = 3_600_000;

function nqElapsed(local: number): number {
  return (local + 6 * HOUR) % DAY;
}

export function nqSessionEnd(open: number): number {
  return open + 23 * HOUR - nqElapsed(open + ny.offset(open));
}

// CME closes at 17:00 NY. A 90m session ends in a 30m slot, an 18h session in a 5h slot.
function nqSessionBars(source: OHLCV[], tf: string, base: string, delayed = false): OHLCV[] {
  const span = timeframeToMs(tf), step = timeframeToMs(base);
  const out: OHLCV[] = [];
  let day = -1, offset = 0, next = -1, end = -1;
  let current: OHLCV | undefined;
  for (const bar of source) {
    const t = bar.time;
    if (Math.floor(t / DAY) !== day) {
      day = Math.floor(t / DAY);
      // DST changes on Sunday, before the trading week starts.
      offset = ny.offset(day * DAY + 12 * HOUR);
    }
    const local = t + offset;
    const elapsed = nqElapsed(local);
    const weekday = (Math.floor((local + 6 * HOUR) / DAY) + 4) % 7;
    if (weekday === 0 || weekday === 6 || elapsed >= 23 * HOUR || t % step) continue;
    const start = t - elapsed % span;
    if (t === start) {
      end = Math.min(start + span, t + 23 * HOUR - elapsed);
      current = { ...bar };
    } else if (current && current.time === start && t === next) {
      current.high = Math.max(current.high, bar.high);
      current.low = Math.min(current.low, bar.low);
      current.close = bar.close;
      current.volume = (current.volume ?? 0) + (bar.volume ?? 0);
    } else {
      current = undefined;
    }
    next = t + step;
    if (current && (next === end || (bar === source.at(-1) && (delayed || Date.now() < end)))) out.push(current);
  }
  return out;
}

function resampleBars(source: OHLCV[], targetTf: string): OHLCV[] {
  const out: OHLCV[] = [];
  const step = timeframeToMs(targetTf);
  let cur: OHLCV | null = null;
  for (const bar of source) {
    const bTime = bucketStartUtc(bar.time, targetTf, step);
    if (!cur || cur.time !== bTime) {
      if (cur) out.push(cur);
      cur = {
        time: bTime,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
        volume: bar.volume ?? 0,
      };
    } else {
      if (bar.high > cur.high) cur.high = bar.high;
      if (bar.low < cur.low) cur.low = bar.low;
      cur.close = bar.close;
      cur.volume = (cur.volume ?? 0) + (bar.volume ?? 0);
    }
  }
  if (cur) out.push(cur);
  return out;
}

function mergeSortedBars(base: OHLCV[], extra: OHLCV[]): OHLCV[] {
  if (extra.length === 0) return base;
  const map = new Map<number, OHLCV>();
  for (const b of base) map.set(b.time, b);
  for (const b of extra) map.set(b.time, b);
  return Array.from(map.values()).sort((a, b) => a.time - b.time);
}

async function loadTupleDataset(relPath: string, gzip: boolean): Promise<OHLCV[]> {
  const url = `./${relPath.replace(/^\/+/, '')}`;
  const res = await fetch(url, { cache: 'no-cache' });
  if (!res.ok) throw new Error(`Failed loading ${url}: HTTP ${res.status}`);

  let text: string;
  if (gzip) {
    const buf = await res.arrayBuffer();
    const bytes = new Uint8Array(buf);
    const isGzipMagic = bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b;
    if (isGzipMagic && typeof DecompressionStream !== 'undefined') {
      const ds = new DecompressionStream('gzip');
      const stream = new Response(bytes).body!.pipeThrough(ds);
      text = await new Response(stream).text();
    } else {
      text = new TextDecoder('utf-8').decode(bytes);
    }
  } else {
    text = await res.text();
  }

  const tuples = JSON.parse(text) as Array<[number, number, number, number, number, number]>;
  const bars: OHLCV[] = new Array(tuples.length);
  for (let i = 0; i < tuples.length; i++) {
    const [time, open, high, low, close, volume] = tuples[i];
    bars[i] = { time, open, high, low, close, volume };
  }
  return bars;
}

async function fetchBinanceRange(
  symbol: string,
  binanceInterval: string,
  opts: { startTime?: number; endTime?: number; limit?: number }
): Promise<OHLCV[]> {
  const qs = new URLSearchParams({
    symbol,
    interval: binanceInterval,
    limit: String(Math.min(1000, Math.max(1, opts.limit ?? 1000))),
  });
  if (opts.startTime !== undefined) qs.set('startTime', String(Math.floor(opts.startTime)));
  if (opts.endTime !== undefined) qs.set('endTime', String(Math.floor(opts.endTime)));

  const res = await fetch(`${BINANCE_REST}?${qs.toString()}`);
  if (!res.ok) throw new Error(`Binance REST HTTP ${res.status}`);
  const rows = (await res.json()) as Array<Array<string | number>>;
  return rows.map((r) => ({
    time: Number(r[0]),
    open: Number(r[1]),
    high: Number(r[2]),
    low: Number(r[3]),
    close: Number(r[4]),
    volume: Number(r[5]),
  }));
}

async function fetchBinanceBars(symbol: string, tf: string, range: BarRange): Promise<OHLCV[]> {
  const native = BINANCE_INTERVAL_MAP[tf];
  if (native) {
    return fetchBinanceRange(symbol, native, { startTime: range.from, endTime: range.to, limit: range.limit });
  }

  // Use the largest exact divisor. A 90m candle needs three 30m bars, not hourly bars.
  const base = tf.endsWith('S') ? '1S' : tf.endsWith('D') ? '1D'
    : String(BINANCE_MINUTES.find((minutes) => Number(tf) % minutes === 0));
  const step = timeframeToMs(tf);
  const ratio = step / timeframeToMs(base);
  const pageSize = Math.floor(1000 / ratio);
  if (!BINANCE_INTERVAL_MAP[base] || pageSize < 1 || !Number.isInteger(ratio)) {
    throw new DataUnavailableError({ reason: 'timeframe', symbol, timeframe: tf, finest: '1S', default: '60' });
  }

  // Limit a switch to eight 1000-bar requests, each covering whole target candles.
  const now = Date.now();
  const last = bucketStartUtc(Math.min(range.to ?? now, now), tf, step);
  const limit = Math.min(range.limit ?? 1000, pageSize * 8);
  const first = Math.max(last - (limit - 1) * step, Math.ceil((range.from ?? 0) / step) * step);
  const pages: Promise<OHLCV[]>[] = [];
  for (let start = first; start <= last; start += pageSize * step) {
    const end = Math.min(start + pageSize * step, last + step);
    pages.push(fetchBinanceRange(symbol, BINANCE_INTERVAL_MAP[base], {
      startTime: start,
      endTime: Math.min(end - 1, now),
      limit: (end - start) / step * ratio,
    }));
  }
  return resampleBars((await Promise.all(pages)).flat(), tf);
}

async function fetchBinanceDeltaSince(symbol: string, binanceInterval: string, sinceMs: number): Promise<OHLCV[]> {
  const all: OHLCV[] = [];
  let cursor = sinceMs;
  const now = Date.now();
  for (let guard = 0; guard < 15 && cursor < now; guard++) {
    const chunk = await fetchBinanceRange(symbol, binanceInterval, { startTime: cursor, limit: 1000 });
    if (chunk.length === 0) break;
    all.push(...chunk);
    const last = chunk[chunk.length - 1].time;
    if (chunk.length < 1000 || last < cursor) break;
    cursor = last + 1;
  }
  return all;
}

function sliceRange(bars: OHLCV[], range: BarRange): OHLCV[] {
  let startIdx = 0;
  let endIdx = bars.length;

  if (range.from !== undefined) {
    // Binary search first bar >= range.from
    let lo = 0;
    let hi = bars.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (bars[mid].time < range.from) lo = mid + 1;
      else hi = mid;
    }
    startIdx = lo;
  }

  if (range.to !== undefined) {
    // Binary search first bar > range.to
    let lo = startIdx;
    let hi = bars.length;
    while (lo < hi) {
      const mid = (lo + hi) >>> 1;
      if (bars[mid].time <= range.to) lo = mid + 1;
      else hi = mid;
    }
    endIdx = lo;
  }

  if (range.limit !== undefined && range.limit > 0 && endIdx - startIdx > range.limit) {
    startIdx = endIdx - range.limit;
  }
  return bars.slice(startIdx, endIdx);
}

const baseCache = new Map<string, Promise<OHLCV[]>>();
const goldParts = new Map<string, Promise<OHLCV[]>>();
const archiveStarts = new Map<string, number>();
let manifestPromise: Promise<DatasetManifest> | undefined;

// Deep history is backfilled in many ranged requests. Build each derived timeframe once per
// source array; a reloaded archive is a new array, so its old results drop out with it.
const derivedCache = new WeakMap<OHLCV[], Map<string, OHLCV[]>>();

function derivedBars(source: OHLCV[], tf: string, build: () => OHLCV[]): OHLCV[] {
  let byTimeframe = derivedCache.get(source);
  if (!byTimeframe) derivedCache.set(source, byTimeframe = new Map());
  let bars = byTimeframe.get(tf);
  if (!bars) byTimeframe.set(tf, bars = build());
  return bars;
}

function cachedBars(cache: Map<string, Promise<OHLCV[]>>, key: string, load: () => Promise<OHLCV[]>) {
  const existing = cache.get(key);
  if (existing) return existing;
  const pending = load().catch(error => {
    if (cache.get(key) === pending) cache.delete(key);
    throw error;
  });
  cache.set(key, pending);
  return pending;
}

async function readManifest(): Promise<DatasetManifest> {
  const res = await fetch('./manifest.json', { cache: 'no-store' });
  if (!res.ok) throw new Error(`无法读取行情清单：HTTP ${res.status}`);
  return res.json();
}

export function loadManifest(): Promise<DatasetManifest> {
  if (!manifestPromise) {
    manifestPromise = readManifest().catch(error => {
      manifestPromise = undefined;
      throw error;
    });
  }
  return manifestPromise;
}

export async function reloadArchives() {
  const previous = await manifestPromise;
  const manifest = await readManifest();
  const changed = new Set<string>();
  for (const market of ['btc', 'nq', 'es', 'xau'] as const) {
    const old: Record<string, Coverage> = previous?.[market]?.timeframes ?? {};
    for (const [tf, frame] of Object.entries(manifest[market]?.timeframes ?? {})) {
      if (JSON.stringify(frame) === JSON.stringify(old[tf])) continue;
      const key = `${market.toUpperCase()}:${tf}`;
      changed.add(key);
      baseCache.delete(key);
      if (key === 'XAU:5') goldParts.clear();
      if (old[tf]?.startUtc !== frame.startUtc) {
        for (const series of archiveStarts.keys()) {
          const [ticker, period] = series.split(':');
          if (archiveKey(ticker, period, manifest) === key) archiveStarts.delete(series);
        }
      }
    }
  }
  manifestPromise = Promise.resolve(manifest);
  return { manifest, changed };
}

export async function getFullBtcSeries(tf: '1D' | '240' | '60'): Promise<OHLCV[]> {
  return cachedBars(baseCache, `BTC:${tf}`, async () => {
    const fileMap: Record<'1D' | '240' | '60', { file: string; gzip: boolean; binIv: string }> = {
      '1D': { file: 'btc/BTC_1D.json', gzip: false, binIv: '1d' },
      '240': { file: 'btc/BTC_4H.json.gz', gzip: true, binIv: '4h' },
      '60': { file: 'btc/BTC_1H.json.gz', gzip: true, binIv: '1h' },
    };
    const cfg = fileMap[tf];
    const stored = await loadTupleDataset(cfg.file, cfg.gzip);
    if (stored.length === 0) return stored;
    const lastMs = stored[stored.length - 1].time;
    try {
      const delta = await fetchBinanceDeltaSince('BTCUSDT', cfg.binIv, lastMs);
      return mergeSortedBars(stored, delta);
    } catch (error) {
      console.warn(`Binance ${cfg.binIv} 续接失败，使用本地历史`, error);
      return stored;
    }
  });
}

export function isNq(ticker: string): boolean {
  return ticker === 'NQ1!' || ticker === 'NQ=F';
}

function isEs(ticker: string): boolean {
  return ticker === 'ES1!' || ticker === 'ES=F';
}

// NQ and ES share the CME equity-index session, so they share the session-aware replay and resampling.
export function isCmeFuture(ticker: string): boolean {
  return isNq(ticker) || isEs(ticker);
}

function futuresMarket(ticker: string): 'nq' | 'es' | null {
  return isNq(ticker) ? 'nq' : isEs(ticker) ? 'es' : null;
}

function isGold(ticker: string): boolean {
  return ticker === 'XAUUSD' || ticker === 'XAU' || ticker === 'XAU/USD';
}

function goldBase(tf: string): '1D' | '60' | '5' {
  return /[DWM]$/.test(tf) ? '1D' : Number(tf) % 60 === 0 ? '60' : '5';
}

export function archiveKey(ticker: string, timeframe: string, manifest: DatasetManifest): string | null {
  const tf = normalizeTimeframe(timeframe);
  if (isGold(ticker)) return `XAU:${goldBase(tf)}`;
  const market = futuresMarket(ticker);
  if (market) {
    const frames = manifest[market]?.timeframes ?? {};
    const base = tf.endsWith('S') ? '1S' : /[DWM]$/.test(tf) ? '1D'
      : NQ_MINUTE_BASES.find(m => frames[m]?.bars && Number(tf) % Number(m) === 0);
    return base && frames[base]?.bars ? `${market.toUpperCase()}:${base}` : null;
  }
  if (ticker === 'BTCUSDT' && BTC_ARCHIVE_TIMEFRAMES.includes(tf)) {
    return `BTC:${/[DWM]$/.test(tf) ? '1D' : tf === '240' ? '240' : '60'}`;
  }
  return null;
}

function futuresFeedLabel(ticker: string, tf: string): string {
  return `${isEs(ticker) ? 'ES1!' : 'NQ1!'} ${timeframeLabel(tf)} · ${tf.endsWith('S') ? '本地秒线档案' : 'Yahoo 延迟档案'}`;
}

async function futuresArchives(market: 'nq' | 'es') {
  const root = market === 'es' ? 'ES1!' : 'NQ1!';
  const manifest = await loadManifest();
  const frames = manifest[market]?.timeframes;
  if (!frames) throw new Error(market === 'es' ? '未初始化 ES，请运行 python scripts\\fetch_btc_history.py --es-only' : '无法读取 NQ 历史数据清单');
  const sources = new Map<string, string>();
  for (const tf of TIMEFRAMES) {
    // Use the largest exact divisor: 8m needs 2m bars, and 90m cannot use 1h bars.
    const key = archiveKey(root, tf, manifest);
    if (key) sources.set(tf, key.slice(key.indexOf(':') + 1));
  }
  if (!sources.size) throw new Error(`${root} 历史数据清单没有可用的 K 线`);
  return { frames, sources, list: [...sources.keys()], root };
}

export async function getFullFuturesSeries(ticker: string, timeframe: string): Promise<OHLCV[]> {
  const market = futuresMarket(ticker)!;
  const tf = normalizeTimeframe(timeframe);
  const { frames, sources, list, root } = await futuresArchives(market);
  const base = sources.get(tf);
  if (!base) {
    throw new DataUnavailableError({ reason: 'timeframe', symbol: root, timeframe, finest: list[0], default: '1D' });
  }
  const cfg = frames[base];
  const bars = await cachedBars(baseCache, `${market.toUpperCase()}:${base}`, () => loadTupleDataset(cfg.file, cfg.gzip));
  return derivedBars(bars, tf, () => Number(tf) > 0 ? nqSessionBars(bars, tf, base)
    : tf === base ? bars : resampleBars(bars, tf));
}

async function getGoldBars(ticker: string, tf: string, range: BarRange): Promise<OHLCV[]> {
  if (!XAU_TIMEFRAMES.includes(tf)) {
    throw new DataUnavailableError({ reason: 'timeframe', symbol: ticker, timeframe: tf, finest: '5', default: '1D' });
  }
  const frames = (await loadManifest()).xau?.timeframes;
  if (!frames) throw new Error('XAUUSD 未初始化，请运行 python scripts\\market_sync.py --seed-gold');
  const base = goldBase(tf);
  const first = Date.parse(frames[base].startUtc);
  archiveStarts.set(`${ticker}:${tf}`, bucketStartUtc(first, tf, timeframeToMs(tf)));
  if (base !== '5') {
    const key = `XAU:${base}`;
    const frame = frames[base];
    const bars = await cachedBars(baseCache, key, () => loadTupleDataset(frame.file, frame.gzip));
    return sliceRange(tf === base ? bars : derivedBars(bars, tf, () => resampleBars(bars, tf)), range);
  }
  // Each intraday divisor tiles a UTC day. Year boundaries never split a target bar.
  const parts = frames['5'].parts;
  let bars: OHLCV[] = [];
  for (let i = parts.length - 1; i >= 0; i--) {
    const part = parts[i];
    if (Date.parse(part.startUtc) > (range.to ?? Infinity) + timeframeToMs(tf)) continue;
    if (Date.parse(part.endUtc) < (range.from ?? 0)) break;
    const rows = await cachedBars(goldParts, part.file, () => {
      const oldest = goldParts.keys().next().value;
      if (oldest && goldParts.size >= 2) goldParts.delete(oldest);
      return loadTupleDataset(part.file, part.gzip);
    });
    bars = sliceRange(tf === base ? rows : resampleBars(rows, tf), range).concat(bars);
    if (range.limit && bars.length >= range.limit) break;
  }
  return sliceRange(bars, range);
}

export function archiveStart(ticker: string, timeframe: string): number | undefined {
  return archiveStarts.get(`${ticker}:${normalizeTimeframe(timeframe)}`);
}

// Calendar replay can look behind the loaded window without paging through a live-only feed.

function spxSession(raw: OHLCV[], minutes:number) {
  const session: OHLCV[]=[];
  let day=-1, start=0;
  for(const bar of raw) {
    const d=Math.floor(bar.time/DAY);
    if(d!==day){day=d;start=d*DAY+9.5*HOUR-ny.offset(bar.time);}
    if(bar.time<start || bar.time>=start+6.5*HOUR) continue;
    const time=bar.time-(bar.time-start)%(minutes*60000);
    const prev=session.at(-1);
    if(prev?.time===time) {
      prev.high=Math.max(prev.high,bar.high);
      prev.low=Math.min(prev.low,bar.low);
      prev.close=bar.close;
    } else session.push({...bar,time});
  }
  return session;
}

async function spxHistory(tf:string) {
  const minute=await cachedBars(baseCache,'SPX:1',()=>loadTupleDataset('spx/SPX_1m.json.gz',true));
  return tf==='1'?minute:derivedBars(minute,tf,()=>spxSession(minute,Number(tf)));
}

function useYahoo(ticker: string, tf: string) {
  return typeof location !== 'undefined' && !isLocalSpxAvailable() && !tf.endsWith('S') && (isSpx(ticker) || isCmeFuture(ticker));
}

type Snapshot = { asOf?: number; bars: OHLCV[]; detail: string; stale: boolean };
const snapshots = new Map<string,{ at: number; pending: Promise<Snapshot> }>();
function rawYahoo(ticker: string, tf: string): Promise<Snapshot> {
  const symbol = isSpx(ticker) ? 'SPX' : isEs(ticker) ? 'ES' : 'NQ';
  const key = symbol + ':' + tf;
  const prior = snapshots.get(key);
  if (prior && Date.now()-prior.at < 24000) return prior.pending;
  const pending = (async () => {
    const minutes = Number(tf);
    const interval = !minutes ? '1d' : symbol==='SPX' ? '1m' : minutes % 60 === 0 ? '1h' : minutes % 5 === 0 ? '5m' : '1m';
    const response = await fetch('/api/market?symbol='+symbol+'&interval='+interval,{cache:'no-store'});
    if (!response.ok) throw Error('Yahoo HTTP '+response.status);
    const {bars: rows, asOf} = await response.json() as {bars:number[][];asOf:number};
    const raw: OHLCV[] = [];
    const unit = interval === '1h' ? HOUR : interval === '5m' ? 300000 : 60000;
    for (const [t,open,high,low,close,volume] of rows) {
      // Yahoo appends a quote with a non-aligned timestamp. Keep the actual candle.
      const offset = symbol === 'SPX' && unit === HOUR ? HOUR/2 : 0;
      if (minutes && (t-offset)%unit) continue;
      const time = minutes ? t : Math.floor((t+ny.offset(t)+(symbol!=='SPX'?6*HOUR:0))/DAY)*DAY;
      if(raw.at(-1)?.time===time) raw.pop();
      raw.push({time,open,high,low,close,volume});
    }
    let bars: OHLCV[];
    if (!minutes) bars = tf==='1D' ? raw : resampleBars(raw,tf);
    else if (symbol!=='SPX') bars = nqSessionBars(raw,tf,String(unit/60000),true);
    else {
      const history=await spxHistory(tf);
      const tail=spxSession(raw,minutes);
      const end=history.at(-1)?.time ?? 0;
      // Preserve complete archived sessions. Replace only the open session and newer bars.
      const cut=Math.floor(end/DAY)*DAY;
      const recent=tail.filter(b=>b.time>=cut);
      bars=history.concat(recent.filter(b=>b.time>end));
      if(recent.length && recent[0].time<=end) {
        let n=history.length;
        while(n && history[n-1].time>=recent[0].time) n--;
        bars=history.slice(0,n).concat(recent);
      }
    }
    if(!bars.length) throw Error('暂无有效行情');
    if(symbol!=='SPX'){
      const archive=await getFullFuturesSeries(ticker,tf).catch(()=>[]);
      bars=mergeSortedBars(archive.filter(b=>b.time<bars[0].time),bars);
    }
    const stale=response.headers.get('X-Stale')==='1' || Date.now()-asOf>30*60000;
    const detail=symbol+' · '+(stale?'休市或缓存': 'Yahoo 延迟')+' · '+germanTime(asOf);
    return {bars,detail,stale,asOf};
  })().catch(async error=>{
    if(prior) {
      const old = await prior.pending.catch(()=>null);
      if(old) return {...old,stale:true,detail:old.detail.replace('Yahoo 延迟','更新失败 · 缓存')};
    }
    if (symbol==='SPX') {
      if(!Number(tf)) throw error;
      return {bars:await spxHistory(tf),detail:'SPX · 更新失败 · 历史档案',stale:true};
    }
    return {bars:await getFullFuturesSeries(ticker,tf),detail:symbol+' · 更新失败 · 历史档案',stale:true};
  });
  snapshots.set(key,{at:Date.now(),pending});
  return pending;
}

async function yahooSeries(ticker:string,tf:string):Promise<Snapshot>{
  if(!isSpx(ticker)) return rawYahoo(ticker,tf);
  const key='combined:'+tf;
  const cached=snapshots.get(key);
  if(cached && Date.now()-cached.at<24000) return cached.pending;
  const pending=(async()=>{
    const minutes=Number(tf);
    const base=minutes%60===0?60:minutes%5===0?5:1;
    const [spot,es,fine]=await Promise.all([
      rawYahoo('SPX',minutes?'1':tf),
      rawYahoo('ES1!',minutes?String(base):tf).catch(()=>null),
      minutes && base===60 ? rawYahoo('ES1!','5').catch(()=>null) : null,
    ]);
    if(!es?.bars.length || es.detail.includes('历史档案') || spot.detail.includes('历史档案')){
      esByFrame.delete(tf);
      return {bars:minutes?derivedBars(spot.bars,tf,()=>spxSession(spot.bars,minutes)):spot.bars,stale:true,detail:'SPX · 数据异常 · 仅现货'};
    }
    let bars=spot.bars, futures=es.bars;
    if(minutes){
      const cutoff=Math.floor((es.asOf??Date.now())/60000)*60000;
      const cash=spot.bars.filter(b=>b.time<=cutoff);
      const combined=composeSpx(cash,es.bars,minutes,base);
      // A 1h bar straddles the opening bell. Use finer bars where available.
      if(fine?.bars.length && !fine.stale){
        const recent=composeSpx(cash,fine.bars.filter(b=>b.time<=cutoff),minutes,5);
        const firstFull=recent.price[1]?.time;
        if(firstFull && recent.price.at(-1)!.time>=combined.price.at(-1)!.time){
          combined.price=combined.price.filter(b=>b.time<firstFull).concat(recent.price.slice(1));
        }
      }
      futures=combined.futures;
      const first=combined.price[0].time;
      const history=await spxHistory(tf);
      const cut=history.findIndex(b=>b.time>=first);
      bars=history.slice(0,cut<0?history.length:cut).concat(combined.price);
    }
    esByFrame.set(tf,new Map(futures.map(b=>[b.time,b])));
    return {bars,stale:es.stale,detail:(minutes?'SPX 盘中 / ES 盘外':'SPX 日线')+' · MACD 用 ES · '+es.detail.split(' · ').slice(1).join(' · ')};
  })();
  snapshots.set(key,{at:Date.now(),pending});
  return pending;
}

export function getArchiveBars(ticker: string, timeframe: string, range: BarRange): Promise<OHLCV[]> | null {
  const tf = normalizeTimeframe(timeframe);
  if (useYahoo(ticker,tf)) return yahooSeries(ticker,tf).then(({bars})=>{archiveStarts.set(ticker+":"+tf,bars[0].time);return sliceRange(bars,range);});
  if (isSpx(ticker)) return getSpxBars(tf).then(data => { if (data.bars.length) archiveStarts.set(`${ticker}:${tf}`, data.bars[0].time); return sliceRange(data.bars, range); });
  if (isGold(ticker)) return getGoldBars(ticker, tf, range);
  let source: Promise<OHLCV[]>;
  if (isCmeFuture(ticker)) {
    source = getFullFuturesSeries(ticker, tf);
  } else if (ticker === 'BTCUSDT' && BTC_ARCHIVE_TIMEFRAMES.includes(tf)) {
    const base = /[DWM]$/.test(tf) ? '1D' : tf === '240' ? '240' : '60';
    source = getFullBtcSeries(base).then((bars) => tf === base ? bars : derivedBars(bars, tf, () => resampleBars(bars, tf)));
  } else {
    return null;
  }
  return source.then((bars) => {
    if (bars.length) archiveStarts.set(`${ticker}:${tf}`, bars[0].time);
    return sliceRange(bars, range);
  });
}

export type LiveFeedStatus = 'ws' | 'rest' | 'delayed' | 'offline';

export class FullHistoryProvider implements DataProvider {
  private onStatus?: (status: LiveFeedStatus, detail: string) => void;

  constructor(opts?: { onStatus?: (status: LiveFeedStatus, detail: string) => void }) {
    this.onStatus = opts?.onStatus;
  }

  info() {
    return {
      name: 'archive',
      displayName: 'Full Timeline Archive + Binance Live',
      supportedTimeframes: TIMEFRAMES,
      capabilities: {
        enumerate: true,
        stream: true,
        symbolInfo: true,
      },
    };
  }

  resolveSymbolIcon({ ticker }: SymbolDescriptor): string | undefined {
    switch (ticker.toUpperCase()) {
      case 'BTCUSDT':
        return new URL('../assets/btc.svg', import.meta.url).href;
      case 'NQ1!':
      case 'NQ=F':
        return new URL('../assets/nq.svg', import.meta.url).href;
      case 'ES1!':
      case 'ES=F':
        return new URL('../assets/es.svg', import.meta.url).href;
      case 'XAUUSD':
        return new URL('../assets/xau.svg', import.meta.url).href;
    }
  }

  async listSymbols(): Promise<SymbolDescriptor[]> {
    return [
      { ticker: 'SPX', prefix: 'CBOE', description: isLocalSpxAvailable() ? 'S&P 500 Cash Index · IBKR Gateway' : '盘中 SPX / 盘外 ES · MACD 使用 ES · 延迟', type: 'index' },
      {
        ticker: 'BTCUSDT',
        prefix: 'BTC',
        description: 'Bitcoin / USDT · 全历史 2010–至今 + Binance 实时',
        type: 'crypto',
      },
      {
        ticker: 'ES1!', prefix: 'CME', type: 'futures',
        description: 'ES 主连 · E-mini 标普 500 期货 · ES=F · 延迟行情',
      },
      {
        ticker: 'NQ1!',
        prefix: 'CME',
        description: 'E-mini Nasdaq-100 Futures (NQ=F · 分钟 / 小时 / 日线 · 延迟档案)',
        type: 'futures',
      },
      {
        ticker: 'XAUUSD',
        prefix: 'SPOT',
        description: '黄金现货 / 美元 · Gold Spot · 历史分时与日线',
        type: 'forex',
      },
      ...Object.entries(BINANCE_TOKENIZED).map(([ticker, description]) => ({
        ticker, prefix: 'BINANCE', description, type: 'stock',
      })),
    ];
  }

  async getSymbolInfo(ticker: string): Promise<SymbolInfo> {
    const clean = ticker.toUpperCase();
    if (isSpx(clean)) {
      return { ticker: 'SPX', description: 'S&P 500 cash index', exchange: 'CBOE', type: 'index', timezone: 'America/New_York', session: isLocalSpxAvailable()?'0930-1600':'24x7', currency: 'USD', mintick: 0.01, volume: false, timeframes: { finest: '1', default: '60', list: SPX_TIMEFRAMES } };
    }
    if (isGold(clean)) {
      return {
        ticker: 'XAUUSD', description: 'Gold Spot / USD', exchange: 'SPOT', type: 'forex',
        timezone: 'Etc/UTC', currency: 'USD', volume: false, mintick: 0.001,
        timeframes: { finest: '5', default: '1D', list: XAU_TIMEFRAMES },
      };
    }
    const futures = futuresMarket(clean);
    if (futures) {
      const list = useYahoo(clean,'1') ? SPX_TIMEFRAMES : (await futuresArchives(futures)).list;
      return {
        ticker: futures === 'es' ? 'ES1!' : 'NQ1!',
        description: futures === 'es'
          ? 'CME E-mini S&P 500 Futures (Delayed Free Archive)'
          : 'CME E-mini Nasdaq-100 Futures (Delayed Free Archive)',
        exchange: 'CME',
        type: 'futures',
        timezone: 'America/New_York',
        session: '24x7',
        currency: 'USD',
        pricescale: 100,
        minmov: 25,
        timeframes: {
          finest: list[0],
          default: '1D',
          list,
        },
      } as SymbolInfo;
    }

    if (clean !== 'BTCUSDT') {
      const tokenized = BINANCE_TOKENIZED[clean];
      return {
        ticker: clean,
        description: tokenized ?? `${clean} (Binance Live via data-api.binance.vision)`,
        exchange: 'BINANCE',
        type: tokenized ? 'stock' : 'crypto',
        timezone: 'Etc/UTC',
        session: '24x7',
        currency: 'USDT',
        pricescale: 100,
        minmov: 1,
        timeframes: {
          finest: '1S',
          default: tokenized ? '1' : '60',
          list: TIMEFRAMES,
        },
      } as SymbolInfo;
    }

    return {
      ticker: 'BTCUSDT',
      description: 'Bitcoin / USDT (2010–Present Full History + Binance Live)',
      exchange: 'BTC',
      type: 'crypto',
      timezone: 'Etc/UTC',
      session: '24x7',
      currency: 'USDT',
      pricescale: 100,
      minmov: 1,
      timeframes: {
        finest: '1S',
        default: '60',
        list: TIMEFRAMES,
      },
    } as SymbolInfo;
  }

  async getBars(ticker: string, timeframe: string, range: BarRange): Promise<OHLCV[]> {
    const clean = ticker.toUpperCase();
    const tf = normalizeTimeframe(timeframe);
    if (useYahoo(clean,tf)) {
      const data=await yahooSeries(clean,tf).catch(error=>{
        this.onStatus?.('offline',clean+' · Yahoo 暂不可用');
        throw error;
      });
      this.onStatus?.(data.stale?'offline':'delayed',data.detail);
      archiveStarts.set(clean+':'+tf,data.bars[0].time);
      return sliceRange(data.bars,range);
    }
    if (isSpx(clean)) {
      const data = await getSpxBars(tf);
      this.onStatus?.(data.stale ? 'offline' : 'rest', 'SPX · IBKR Gateway · ' + (data.stale ? 'STALE' : data.quoteMode === 'live' ? 'LIVE' : data.quoteMode ?? 'delay unverified') + ' · ' + data.fetchedAt);
      return sliceRange(data.bars, range);
    }
    if (!isCmeFuture(clean) && !isGold(clean) && !TIMEFRAMES.includes(tf)) {
      throw new DataUnavailableError({
        reason: 'timeframe',
        symbol: clean,
        timeframe,
        finest: '1S',
        default: '60',
      });
    }

    const bars = await (getArchiveBars(clean, tf, range) ?? fetchBinanceBars(clean, tf, range));
    if (isCmeFuture(clean)) this.onStatus?.('delayed', futuresFeedLabel(clean, tf));
    return bars;
  }

  subscribe(ticker: string, timeframe: string, onBar: (bar: OHLCV) => void): () => void {
    const clean = ticker.toUpperCase();
    const tf = normalizeTimeframe(timeframe);
    const label = `${clean} ${timeframeLabel(tf)}`;
    if (useYahoo(clean,tf)) {
      let closed=false, busy=false, timer=0, lastTime=0;
      const poll=async()=>{
        if(closed || busy || document.hidden) return;
        busy=true;
        clearTimeout(timer);
        try {
          const data=await yahooSeries(clean,tf);
          if(closed) return;
          this.onStatus?.(data.stale?'offline':'delayed',data.detail);
          const latest=data.bars.at(-1);
          if(latest && !(data.stale && data.detail.includes('历史档案'))){
            let i=data.bars.length-1;
            while(i>0 && lastTime && data.bars[i-1].time>=lastTime) i--;
            for(;i<data.bars.length;i++) if(data.bars[i].time>=lastTime) onBar(data.bars[i]);
            lastTime=Math.max(lastTime,latest.time);
          }
        } catch {
          if(!closed) this.onStatus?.('offline',label+' · 更新失败，正在重试');
        } finally {
          busy=false;
          if(!closed) timer=window.setTimeout(poll,30000);
        }
      };
      document.addEventListener('visibilitychange',poll);
      void poll();
      return ()=>{ closed=true; clearTimeout(timer); document.removeEventListener('visibilitychange',poll); };
    }
    if (isSpx(clean)) {
      let closed = false, timer: number | undefined, previousTime: number | undefined;
      const poll = async () => {
        if (closed) return;
        try {
          const data = await getSpxBars(tf);
          if(closed) return;
          const previous = data.bars.at(-2), last = data.bars.at(-1);
          this.onStatus?.(data.stale ? 'offline' : 'rest', label + ' · IBKR Gateway · ' + (data.stale ? 'STALE' : data.quoteMode === 'live' ? 'LIVE' : data.quoteMode ?? 'delay unverified') + ' · ' + data.fetchedAt);
          if (previous && previous.time === previousTime) onBar(previous);
          if (last) { onBar(last); previousTime=last.time; }
        } catch (e) {
          if (!closed) this.onStatus?.('offline', label + ' · Gateway offline: ' + String(e));
        }
        if (!closed) timer = window.setTimeout(poll, 30000);
      };
      void poll();
      return () => { closed=true; if(timer!==undefined) window.clearTimeout(timer); };
    }
    if (isGold(clean)) {
      this.onStatus?.('delayed', `${label} · ${goldBase(tf) === '1D' ? '现货日线 · 新浪' : '历史分时 · 非实时'}`);
      return () => {};
    }
    if (isCmeFuture(clean)) {
      this.onStatus?.('delayed', futuresFeedLabel(clean, tf));
      return () => {};
    }

    const binIv = BINANCE_INTERVAL_MAP[tf];
    let closed = false;
    let ws: WebSocket | null = null;
    let pollTimer: number | null = null;

    const wsSym = clean.toLowerCase();
    const startRestPoll = () => {
      if (closed || pollTimer !== null) return;
      const detail = `${label} · Binance 实时轮询`;
      this.onStatus?.('rest', detail);
      let lastTime: number | undefined;
      const poll = async () => {
        if (closed) return;
        const latest = await fetchBinanceBars(clean, tf, { limit: 2 }).catch((err: unknown) => {
          if (!closed) this.onStatus?.('offline', `${label} · 行情更新失败：${err instanceof Error ? err.message : String(err)}`);
          return null;
        });
        if (closed) return;
        const last = latest?.at(-1);
        if (last) {
          this.onStatus?.('rest', detail);
          const previous = latest?.at(-2);
          if (previous && previous.time === lastTime) onBar(previous);
          onBar(last);
          lastTime = last.time;
        }
        if (!closed) pollTimer = window.setTimeout(poll, tf.endsWith('S') ? 1000 : 4000);
      };
      void poll();
    };

    if (!binIv) {
      startRestPoll();
      return () => {
        closed = true;
        if (pollTimer !== null) window.clearTimeout(pollTimer);
      };
    }

    this.onStatus?.('ws', `${label} · 正在连接 Binance 实时流`);
    let hostIdx = 0;
    const connectWs = () => {
      if (closed) return;
      const host = BINANCE_WS_HOSTS[hostIdx];
      try {
        ws = new WebSocket(`${host}/${wsSym}@kline_${binIv}`);
      } catch {
        startRestPoll();
        return;
      }

      let opened = false;
      const fallbackTimeout = window.setTimeout(() => {
        if (!opened && !closed) {
          try {
            ws?.close();
          } catch {
            // ignore
          }
        }
      }, 4500);

      ws.onopen = () => {
        if (closed) return;
        opened = true;
        window.clearTimeout(fallbackTimeout);
        this.onStatus?.('ws', `${label} · Binance WS 实时`);
      };

      ws.onmessage = (evt) => {
        if (closed) return;
        try {
          const msg = JSON.parse(String(evt.data));
          const k = msg.k;
          if (!k) return;
          onBar({
            time: Number(k.t),
            open: Number(k.o),
            high: Number(k.h),
            low: Number(k.l),
            close: Number(k.c),
            volume: Number(k.v),
          });
        } catch {
          // ignore malformed tick
        }
      };

      ws.onerror = () => {
        // handled in onclose
      };

      ws.onclose = () => {
        window.clearTimeout(fallbackTimeout);
        if (closed) return;
        if (!opened && hostIdx + 1 < BINANCE_WS_HOSTS.length) {
          hostIdx++;
          connectWs();
        } else {
          startRestPoll();
        }
      };
    };

    connectWs();

    return () => {
      closed = true;
      if (pollTimer !== null) window.clearTimeout(pollTimer);
      try {
        ws?.close();
      } catch {
        // ignore
      }
    };
  }
}
