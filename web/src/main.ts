import { linkLevels } from './ui/globalLines';
import { prepareLayout } from './ui/layouts';
import './styles/tv-style.css';

import { registerLocale, registerTheme } from '@luxalgo/vela';
import zhHans from '@luxalgo/vela/locales/zh-Hans';
import { getDrawingType, registerDrawingType } from '@luxalgo/vela/plugin';
import { decodeState, encodeState, memoryStorageAdapter, registerLayout, VelaWorkspace } from '@luxalgo/vela/workspace';
import { localStorageAdapter } from '@luxalgo/vela/widget';
import { PineWorkerEngine } from '@luxalgo/vela-pinets';

import { esByFrame } from './providers/spxComposite';
import { isLocalSpxAvailable } from './providers/ibkrSpx';
import { FullHistoryProvider, normalizeTimeframe, TIMEFRAMES, type LiveFeedStatus } from './providers/fullHistoryProvider';
import { PRICE_EMA, STRATEGY_PRESETS } from './strategies/presets';
import { tvDarkTheme, tvLightTheme } from './theme/tvTheme';
import { mountChartReplay } from './ui/chartReplay';
import { mountChartToolbar } from './ui/chartToolbar';
import { mountStrategyDrawer, type StrategyDrawerController } from './ui/strategyDrawer';
import { TvRenderer } from './ui/timeGrid';

// 1. Register Simplified Chinese locale & TradingView Supercharts Dark/Light themes
registerLocale(zhHans);
registerTheme({ id: 'tv-dark', label: 'TradingView Dark', theme: tvDarkTheme });
registerTheme({ id: 'tv-light', label: 'TradingView Light', theme: tvLightTheme });

// Keep Vela's vertical-line geometry and persistence, but expose its text editor up front.
const verticalLine = getDrawingType('vline');
if (!verticalLine) throw new Error('Missing Vela vertical line tool');
registerDrawingType({
  ...verticalLine,
  label: '垂直线',
  placementHint: '单击放置垂直线，选中后点 T 添加文字',
  create: (init) => {
    const line = verticalLine.create(init);
    const schema = line.schema();
    line.schema = () => ({ ...schema, textIsContent: true });
    return line;
  },
});

const velaRoot = document.getElementById('vela-root');
const drawerEl = document.getElementById('bottom-drawer');
const resizerEl = document.getElementById('drawer-resizer');

if (!velaRoot || !drawerEl || !resizerEl) {
  throw new Error('Missing required root DOM nodes');
}

let drawerCtrl: StrategyDrawerController | null = null;
const pendingStatus: { status: LiveFeedStatus; detail: string } = {
  status: 'ws',
  detail: 'BTCUSDT 1h · 正在连接 Binance 实时流',
};

const fullHistoryProvider = new FullHistoryProvider({
  onStatus(status, detail) {
    if (pendingStatus.status === status && pendingStatus.detail === detail) return;
    pendingStatus.status = status;
    pendingStatus.detail = detail;
    drawerCtrl?.setFeedStatus(status, detail);
  },
});

function chartBackend(): 'auto' | 'canvas2d' {
  // Chrome can expose software WebGL2, where uploading the Pine overlay stalls each pan frame.
  const gl = document.createElement('canvas').getContext('webgl2', {
    failIfMajorPerformanceCaveat: true, antialias: false, depth: false,
  });
  if (!gl) return 'canvas2d';
  gl.getExtension('WEBGL_lose_context')?.loseContext();
  return 'auto';
}

// 2. Mount VelaWorkspace styled after TradingView Supercharts Dark
const params = new URLSearchParams(location.search);
const practice = params.get('replay') === '5';
const markets: Record<string, string> = {
  SPX: 'CBOE:SPX', 'ES1!': 'CME:ES1!', ES: 'CME:ES1!',
  'NQ1!': 'CME:NQ1!', XAUUSD: 'SPOT:XAUUSD',
  QQQBUSDT: 'BINANCE:QQQBUSDT',
};
const ticker = params.get('market') ?? '';
const practiceSymbol = Object.hasOwn(markets, ticker) ? markets[ticker] : 'BTC:BTCUSDT';
const fivePeriods = ['6D', '1D', '720', '360', '180'];
registerLayout({
  id: 'five-replay', label: '五图 · 上三下二',
  cols: [1, 1, 1, 1, 1, 1], rows: [1, 1],
  areas: ['a a b b c c', 'd d d e e e'],
  cells: Array.from('abcde', (area, i) => ({ id: `c${i + 1}`, area })),
});
const storage = practice ? memoryStorageAdapter() : localStorageAdapter();
const previousOverlay = STRATEGY_PRESETS.find(p => p.id === 'ema21-52')!.name;
// Beyond one ~10k-bar chunk Vela paints the recent window first, then backfills older bars
// backward in bounded ranged requests while the chart stays interactive.
const HISTORY_BARS = 20_000;
class MarketPineEngine extends PineWorkerEngine {
  override execute(...[req,handlers]:Parameters<PineWorkerEngine['execute']>){
    if(!isLocalSpxAvailable() && req.market.symbol.split(':').pop()==='SPX' && req.prepared.meta.title.startsWith('MACD 经典副图')){
      const tf=normalizeTimeframe(req.market.timeframe);
      const getBars=()=>{
        const source=req.getBars?.()??req.bars;
        const map=esByFrame.get(tf);
        if(!map) return [];
        return source.map(b=>map.get(b.time)).filter(b=>b!==undefined);
      };
      return super.execute({...req,bars:getBars(),getBars},handlers);
    }
    return super.execute(req,handlers);
  }
}
const workspace = new VelaWorkspace(velaRoot, {
  layout: '1',
  symbol: 'BTC:BTCUSDT',
  timeframe: '60',
  bars: HISTORY_BARS,
  live: true,
  renderer: TvRenderer,
  nativeBackend: chartBackend(),
  theme: tvDarkTheme,
  locale: 'zh-Hans',
  messages: {
    'widget.timeframe.short.days': '{n}d',
    'widget.timeframe.short.weeks': '{n}w',
    'widget.topbar.screenshot': '下载截图 (Ctrl+Shift+S)',
  },
  upColor: '#089981',
  downColor: '#F23645',
  volume: false,
  statusline: true,
  watermark: true,
  bottombar: true,
  sidebar: false,
  topbar: { right: ['actions', 'alerts', 'screenshot', 'fullscreen'] },
  drawingToolbar: true,
  sync: { drawings:true },
  persist: 'macd-tv-supercharts-v1',
  timeframes: TIMEFRAMES,
  storage: {
    ...storage,
    get(key) {
      const raw = storage.get(key);
      const saved = typeof raw === 'string' ? decodeState(raw) : null;
      if (saved) {
        prepareLayout(saved);
        if (!saved.ext?.volumeOptIn) {
          for (const cell of saved.charts ?? []) {
            if (cell.indicators) cell.indicators.natives=cell.indicators.natives.filter(n=>(typeof n==='string'?n:n.type)!=='volume');
          }
          saved.ext={...saved.ext,volumeOptIn:true};
        }
      }
      if (saved?.ext?.tvPriceEmaInitialized) {
        if (practice || saved.ext.tvHistoryBars === HISTORY_BARS) return encodeState(saved);
        // One-time migration: saved charts still ask for the old 2000-bar window.
        return encodeState({
          ...saved,
          charts: (saved.charts ?? []).map(cell => ({ ...cell, bars: Math.max(cell.bars ?? 0, HISTORY_BARS) })),
          ext: { ...saved.ext, tvHistoryBars: HISTORY_BARS },
        });
      }
      for (const cell of saved?.charts ?? []) {
        if (!cell.indicators) continue;
        const ledger = cell.indicators.manifest.filter(e => (typeof e === 'string' ? e : e.name) !== previousOverlay);
        if (!ledger.some(e => (typeof e === 'string' ? e : e.name) === PRICE_EMA.name)) ledger.unshift(PRICE_EMA.name);
        cell.indicators.manifest = ledger;
      }
      return encodeState({
        version: 1, layout: practice ? 'five-replay' : '1',
        charts: practice ? fivePeriods.map((timeframe, i) => ({
          id: `c${i + 1}`, symbol: practiceSymbol, timeframe, bars: 2000,
        })) : [],
        ...saved,
        ext: { ...saved?.ext, volumeOptIn: true, tvTimeframesInitialized: true, tvPriceEmaInitialized: true, tvHistoryBars: HISTORY_BARS },
        // Vela omits an empty favorites array, including when the user removed the last star.
        timeframeFavorites: saved?.ext?.tvTimeframesInitialized ? saved.timeframeFavorites
          : saved?.timeframeFavorites ?? TIMEFRAMES.filter((tf) => tf !== '1W' && tf !== '1M'),
      });
    },
  },
  providers: {
    archive: () => fullHistoryProvider,
  },
  engines: {
    pine: () => new MarketPineEngine(),
  },
  indicators: [
    { ...PRICE_EMA, language: 'pine', enabled: true },
    ...STRATEGY_PRESETS.filter(p => p.id !== 'ema21-52').map(p => ({
      name: p.name, language: 'pine', script: p.code, enabled: p.id === 'macd-sub',
    })),
  ],
});
function bindSession(cell:typeof workspace.active){
  const sync=()=>cell.host.toggleAttribute('data-spx-session',cell.chart.market.symbol?.split(':').pop()==='SPX');
  sync();
  cell.chart.on('load:start',sync);
  cell.chart.on('market:changed',sync);
}
workspace.setTimezone('Europe/Berlin');
workspace.cells().forEach(bindSession);
workspace.on('cell:created',({id})=>{const cell=workspace.cell(id);if(cell)bindSession(cell);});
workspace.sync.set('drawings', true);
linkLevels(workspace);
mountChartToolbar(workspace);
mountChartReplay(workspace, practice, () => drawerCtrl?.scheduleRefresh());

// 3. Mount TradingView-style bottom Strategy Tester, Trade List & Pine Editor
drawerCtrl = mountStrategyDrawer(drawerEl, resizerEl, workspace);
drawerCtrl.setFeedStatus(pendingStatus.status, pendingStatus.detail);

// Expose workspace handle for debugging/automation
(window as unknown as { __VELA_WORKSPACE__?: VelaWorkspace }).__VELA_WORKSPACE__ = workspace;
