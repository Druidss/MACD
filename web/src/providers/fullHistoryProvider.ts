import { DataUnavailableError } from '@luxalgo/vela';
import type { BarRange, DataProvider, OHLCV, SymbolDescriptor, SymbolInfo } from '@luxalgo/vela';

export interface DatasetManifest {
  updatedAt: string;
  format: string;
  btc: {
    symbol: string;
    genesisUtc: string;
    preMarketZeroDays: number;
    timeframes: Record<
      string,
      {
        file: string;
        gzip: boolean;
        bars: number;
        startUtc: string;
        endUtc: string;
        bytes: number;
        provenance?: Array<{ range: string; source: string }>;
      }
    >;
  };
  nq: {
    symbol: string;
    note: string;
    timeframes: Record<
      string,
      {
        file: string;
        gzip: boolean;
        bars: number;
        startUtc: string;
        endUtc: string;
        bytes: number;
      }
    >;
  };
}

const BINANCE_REST = 'https://data-api.binance.vision/api/v3/klines';
const BINANCE_WS_HOSTS = [
  'wss://data-stream.binance.vision/ws',
  'wss://stream.binance.com:9443/ws',
];

const BINANCE_INTERVAL_MAP: Record<string, string> = {
  '1': '1m',
  '3': '3m',
  '5': '5m',
  '15': '15m',
  '30': '30m',
  '60': '1h',
  '120': '2h',
  '240': '4h',
  '360': '6h',
  '720': '12h',
  '1D': '1d',
  '3D': '3d',
  '1W': '1w',
  '1M': '1M',
};

export function normalizeTimeframe(tf: string): string {
  const s = tf.trim();
  if (/^\d+$/.test(s)) return s;
  const lower = s.toLowerCase();
  if (lower.endsWith('m') && s !== '1M' && s !== 'M') {
    const n = Number.parseInt(lower, 10);
    if (Number.isFinite(n)) return String(n);
  }
  if (lower.endsWith('h')) {
    const n = Number.parseInt(lower, 10);
    if (Number.isFinite(n)) return String(n * 60);
  }
  const upper = s.toUpperCase();
  if (upper === 'D' || upper === '1D') return '1D';
  if (upper === 'W' || upper === '1W') return '1W';
  if (upper === 'M' || upper === '1M') return '1M';
  return upper;
}

function tfToMs(tf: string): number {
  const norm = normalizeTimeframe(tf);
  if (/^\d+$/.test(norm)) return Number(norm) * 60_000;
  if (norm.endsWith('D')) return Number(norm.slice(0, -1) || '1') * 86_400_000;
  if (norm.endsWith('W')) return Number(norm.slice(0, -1) || '1') * 7 * 86_400_000;
  if (norm.endsWith('M')) return Number(norm.slice(0, -1) || '1') * 30 * 86_400_000;
  return 3_600_000;
}

function bucketStartUtc(timeMs: number, tf: string): number {
  const norm = normalizeTimeframe(tf);
  if (norm === '1W') {
    const d = new Date(timeMs);
    const day = d.getUTCDay(); // 0=Sun, 1=Mon
    const diffToMon = (day + 6) % 7;
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - diffToMon);
  }
  if (norm === '1M') {
    const d = new Date(timeMs);
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1);
  }
  const step = tfToMs(norm);
  return Math.floor(timeMs / step) * step;
}

function resampleBars(source: OHLCV[], targetTf: string): OHLCV[] {
  const out: OHLCV[] = [];
  let cur: OHLCV | null = null;
  for (const bar of source) {
    const bTime = bucketStartUtc(bar.time, targetTf);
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
  const res = await fetch(url);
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
let manifestPromise: Promise<DatasetManifest | null> | null = null;

export function loadManifest(): Promise<DatasetManifest | null> {
  if (!manifestPromise) {
    manifestPromise = fetch('./manifest.json')
      .then((r) => (r.ok ? (r.json() as Promise<DatasetManifest>) : null))
      .catch(() => null);
  }
  return manifestPromise;
}

export async function getFullBtcSeries(tf: '1D' | '240' | '60'): Promise<OHLCV[]> {
  const key = `BTC:${tf}`;
  if (!baseCache.has(key)) {
    const fileMap: Record<'1D' | '240' | '60', { file: string; gzip: boolean; binIv: string }> = {
      '1D': { file: 'btc/BTC_1D.json', gzip: false, binIv: '1d' },
      '240': { file: 'btc/BTC_4H.json.gz', gzip: true, binIv: '4h' },
      '60': { file: 'btc/BTC_1H.json.gz', gzip: true, binIv: '1h' },
    };
    const cfg = fileMap[tf];
    baseCache.set(
      key,
      (async () => {
        const stored = await loadTupleDataset(cfg.file, cfg.gzip);
        if (stored.length === 0) return stored;
        const lastMs = stored[stored.length - 1].time;
        try {
          const delta = await fetchBinanceDeltaSince('BTCUSDT', cfg.binIv, lastMs);
          return mergeSortedBars(stored, delta);
        } catch {
          // Offline fallback: return full stored dataset cleanly
          return stored;
        }
      })()
    );
  }
  return baseCache.get(key)!;
}

export async function getFullNqSeries(tf: '1D' | '60'): Promise<OHLCV[]> {
  const key = `NQ:${tf}`;
  if (!baseCache.has(key)) {
    const cfg =
      tf === '1D'
        ? { file: 'nq/NQ_1D.json', gzip: false }
        : { file: 'nq/NQ_1H.json.gz', gzip: true };
    baseCache.set(key, loadTupleDataset(cfg.file, cfg.gzip));
  }
  return baseCache.get(key)!;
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
      supportedTimeframes: ['1', '5', '15', '30', '60', '120', '240', '360', '720', '960', '1D', '2D', '3D', '4D', '1W', '1M'],
      capabilities: {
        enumerate: true,
        stream: true,
        symbolInfo: true,
      },
    };
  }

  async listSymbols(): Promise<SymbolDescriptor[]> {
    return [
      {
        ticker: 'BTCUSDT',
        prefix: 'BTC',
        description: 'Bitcoin / USDT · 全历史 2010–至今 + Binance 实时',
        type: 'crypto',
      },
      {
        ticker: 'NQ1!',
        prefix: 'CME',
        description: 'E-mini Nasdaq-100 Futures (NQ=F · 2000–至今 · 免费延迟源)',
        type: 'futures',
      },
      {
        ticker: 'ETHUSDT',
        prefix: 'BINANCE',
        description: 'Ethereum / USDT · Binance 实时',
        type: 'crypto',
      },
      {
        ticker: 'SOLUSDT',
        prefix: 'BINANCE',
        description: 'Solana / USDT · Binance 实时',
        type: 'crypto',
      },
      {
        ticker: 'BNBUSDT',
        prefix: 'BINANCE',
        description: 'BNB / USDT · Binance 实时',
        type: 'crypto',
      },
    ];
  }

  async getSymbolInfo(ticker: string): Promise<SymbolInfo> {
    const clean = ticker.toUpperCase();
    if (clean === 'NQ1!' || clean === 'NQ=F') {
      return {
        ticker: 'NQ1!',
        description: 'CME E-mini Nasdaq-100 Futures (Delayed Free Archive)',
        exchange: 'CME',
        type: 'futures',
        timezone: 'America/New_York',
        session: '24x7',
        currency: 'USD',
        pricescale: 100,
        minmov: 25,
        timeframes: {
          finest: '60',
          default: '1D',
          list: ['60', '120', '240', '1D', '1W', '1M'],
        },
      } as SymbolInfo;
    }

    if (clean !== 'BTCUSDT') {
      return {
        ticker: clean,
        description: `${clean} (Binance Live via data-api.binance.vision)`,
        exchange: 'BINANCE',
        type: 'crypto',
        timezone: 'Etc/UTC',
        session: '24x7',
        currency: 'USDT',
        pricescale: 100,
        minmov: 1,
        timeframes: {
          finest: '1',
          default: '60',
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
        finest: '1',
        default: '60',
      },
    } as SymbolInfo;
  }

  async getBars(ticker: string, timeframe: string, range: BarRange): Promise<OHLCV[]> {
    const clean = ticker.toUpperCase();
    const tf = normalizeTimeframe(timeframe);

    if (clean === 'NQ1!' || clean === 'NQ=F') {
      this.onStatus?.('delayed', 'NQ1! · 本地26年日线/2年1H (延迟源)');
      if (/^\d+$/.test(tf) && Number(tf) < 60) {
        throw new DataUnavailableError({
          reason: 'timeframe',
          symbol: 'NQ1!',
          timeframe: tf,
          finest: '60',
          default: '1D',
        });
      }
      let series: OHLCV[];
      if (tf === '1D') {
        series = await getFullNqSeries('1D');
      } else if (tf === '1W' || tf === '1M' || tf.endsWith('D')) {
        series = resampleBars(await getFullNqSeries('1D'), tf);
      } else if (tf === '60') {
        series = await getFullNqSeries('60');
      } else {
        series = resampleBars(await getFullNqSeries('60'), tf);
      }
      return sliceRange(series, range);
    }

    // Other Binance spot pairs (ETHUSDT, SOLUSDT, BNBUSDT, ...)
    if (clean !== 'BTCUSDT') {
      const binIv = BINANCE_INTERVAL_MAP[tf] ?? '1h';
      const limit = Math.min(1000, range.limit ?? 1000);
      return fetchBinanceRange(clean, binIv, {
        startTime: range.from,
        endTime: range.to,
        limit,
      });
    }

    // BTCUSDT full timeline + Binance live
    if (tf === '1D') {
      const series = await getFullBtcSeries('1D');
      return sliceRange(series, range);
    }
    if (tf === '2D' || tf === '3D' || tf === '4D' || tf === '1W' || tf === '1M') {
      const base = await getFullBtcSeries('1D');
      return sliceRange(resampleBars(base, tf), range);
    }
    if (tf === '240') {
      const series = await getFullBtcSeries('240');
      return sliceRange(series, range);
    }
    if (tf === '60') {
      const series = await getFullBtcSeries('60');
      return sliceRange(series, range);
    }
    if (/^\d+$/.test(tf) && Number(tf) > 60) {
      const base = await getFullBtcSeries('60');
      return sliceRange(resampleBars(base, tf), range);
    }

    // Sub-hourly (1m, 3m, 5m, 15m, 30m): fetch live directly from Binance Vision
    const binIv = BINANCE_INTERVAL_MAP[tf] ?? '15m';
    const limit = Math.min(1000, range.limit ?? 1000);
    const bars = await fetchBinanceRange('BTCUSDT', binIv, {
      startTime: range.from,
      endTime: range.to,
      limit,
    });
    return bars;
  }

  subscribe(ticker: string, timeframe: string, onBar: (bar: OHLCV) => void): () => void {
    const clean = ticker.toUpperCase();
    if (clean === 'NQ1!' || clean === 'NQ=F') {
      this.onStatus?.('delayed', 'NQ1! · 免费延迟档案');
      return () => {};
    }

    const tf = normalizeTimeframe(timeframe);
    const binIv = BINANCE_INTERVAL_MAP[tf];
    let closed = false;
    let ws: WebSocket | null = null;
    let pollTimer: number | null = null;

    const wsSym = clean.toLowerCase();
    const startRestPoll = () => {
      if (closed || pollTimer !== null) return;
      const pollIv = binIv ?? '1h';
      this.onStatus?.('rest', `${clean} ${tf} · Binance 实时轮询`);
      const poll = async () => {
        if (closed) return;
        try {
          const latest = await fetchBinanceRange(clean, pollIv, { limit: 2 });
          const last = latest[latest.length - 1];
          if (last) {
            if (!binIv) {
              onBar({ ...last, time: bucketStartUtc(last.time, tf) });
            } else {
              onBar(last);
            }
          }
        } catch {
          this.onStatus?.('offline', `${clean} · 离线本地全历史模式`);
        }
      };
      pollTimer = window.setInterval(poll, 4000);
      void poll();
    };

    if (!binIv) {
      startRestPoll();
      return () => {
        closed = true;
        if (pollTimer !== null) window.clearInterval(pollTimer);
      };
    }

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
        opened = true;
        window.clearTimeout(fallbackTimeout);
        this.onStatus?.('ws', `${clean} ${tf} · Binance 0延迟 WS 实时`);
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
      if (pollTimer !== null) window.clearInterval(pollTimer);
      try {
        ws?.close();
      } catch {
        // ignore
      }
    };
  }
}
