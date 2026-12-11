import './styles/tv-style.css';

import { registerLocale, registerTheme } from '@luxalgo/vela';
import zhHans from '@luxalgo/vela/locales/zh-Hans';
import { VelaWorkspace } from '@luxalgo/vela/workspace';
import { PineWorkerEngine } from '@luxalgo/vela-pinets';

import { FullHistoryProvider, type LiveFeedStatus } from './providers/fullHistoryProvider';
import { STRATEGY_PRESETS } from './strategies/presets';
import { tvDarkTheme, tvLightTheme } from './theme/tvTheme';
import { mountStrategyDrawer, type StrategyDrawerController } from './ui/strategyDrawer';

// 1. Register Simplified Chinese locale & TradingView Supercharts Dark/Light themes
registerLocale(zhHans);
registerTheme({ id: 'tv-dark', label: 'TradingView Dark', theme: tvDarkTheme });
registerTheme({ id: 'tv-light', label: 'TradingView Light', theme: tvLightTheme });

const velaRoot = document.getElementById('vela-root');
const drawerEl = document.getElementById('bottom-drawer');
const resizerEl = document.getElementById('drawer-resizer');

if (!velaRoot || !drawerEl || !resizerEl) {
  throw new Error('Missing required root DOM nodes');
}

let drawerCtrl: StrategyDrawerController | null = null;
const pendingStatus: { status: LiveFeedStatus; detail: string } = {
  status: 'ws',
  detail: 'BTCUSDT 1H · 正在连接 Binance 实时流',
};

const fullHistoryProvider = new FullHistoryProvider({
  onStatus(status, detail) {
    pendingStatus.status = status;
    pendingStatus.detail = detail;
    drawerCtrl?.setFeedStatus(status, detail);
  },
});

// 2. Mount VelaWorkspace styled after TradingView Supercharts Dark
const workspace = new VelaWorkspace(velaRoot, {
  layout: '1',
  symbol: 'BTC:BTCUSDT',
  timeframe: '60',
  bars: 2000,
  live: true,
  theme: tvDarkTheme,
  locale: 'zh-Hans',
  upColor: '#089981',
  downColor: '#F23645',
  volume: true,
  statusline: true,
  watermark: true,
  bottombar: true,
  sidebar: true,
  drawingToolbar: true,
  persist: 'macd-tv-supercharts-v1',
  timeframes: ['15', '60', '120', '240', '360', '720', '1D', '2D', '4D', '1W'],
  providers: {
    archive: () => fullHistoryProvider,
  },
  engines: {
    pine: () => new PineWorkerEngine(),
  },
  indicators: STRATEGY_PRESETS.map((preset) => ({
    name: preset.name,
    language: 'pine',
    script: preset.code,
    enabled: preset.id === 'ema21-52' || preset.id === 'macd-sub',
  })),
});

// 3. Mount TradingView-style bottom Strategy Tester, Trade List & Pine Editor
drawerCtrl = mountStrategyDrawer(drawerEl, resizerEl, workspace);
drawerCtrl.setFeedStatus(pendingStatus.status, pendingStatus.detail);

// Expose workspace handle for debugging/automation
(window as unknown as { __VELA_WORKSPACE__?: VelaWorkspace }).__VELA_WORKSPACE__ = workspace;
