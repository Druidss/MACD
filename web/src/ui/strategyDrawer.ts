import { berlin, germanTime } from './chartClock';
import { mountLayouts, prepareLayout } from './layouts';
import type { VelaWorkspace } from '@luxalgo/vela/workspace';
import {
  archiveKey,
  getArchiveBars,
  getFullBtcSeries,
  loadManifest,
  reloadArchives,
  timeframeLabel,
  type DatasetManifest,
  type LiveFeedStatus,
} from '../providers/fullHistoryProvider';
import {
  runMacdEmaBacktest,
  type BacktestResult,
  type StrategyParams,
  type TradeRecord,
} from '../strategies/backtester';
import { STRATEGY_PRESETS } from '../strategies/presets';

type DrawerTab = 'layouts' | 'tester' | 'trades' | 'editor' | 'data';

function escapeHtml(s: string): string {
  return s
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

function fmtDateTime(ms: number): string {
  if (!ms) return '-';
  return berlin.format(ms).slice(0,16).replace('T',' ');
}

function fmtMoney(v: number): string {
  const sign = v >= 0 ? '+' : '-';
  return `${sign}$${Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}`;
}

function fmtPct(v: number): string {
  const sign = v >= 0 ? '+' : '';
  return `${sign}${v.toFixed(2)}%`;
}

function renderEquitySvg(curve: Array<{ time: number; equity: number }>, initialCap: number): string {
  if (curve.length < 2) {
    return '<svg viewBox="0 0 300 46" width="100%" height="46"><text x="10" y="27" fill="#787B86" font-size="11">暂无成交曲线</text></svg>';
  }
  const w = 360;
  const h = 46;
  const padY = 4;
  let minEq = initialCap;
  let maxEq = initialCap;
  for (const pt of curve) {
    if (pt.equity < minEq) minEq = pt.equity;
    if (pt.equity > maxEq) maxEq = pt.equity;
  }
  const span = Math.max(1, maxEq - minEq);
  const toX = (i: number) => (i / (curve.length - 1)) * w;
  const toY = (eq: number) => h - padY - ((eq - minEq) / span) * (h - padY * 2);

  const pts = curve.map((pt, i) => `${toX(i).toFixed(1)},${toY(pt.equity).toFixed(1)}`).join(' ');
  const baseY = toY(initialCap).toFixed(1);
  const lastEq = curve[curve.length - 1].equity;
  const stroke = lastEq >= initialCap ? '#089981' : '#F23645';
  const fill = lastEq >= initialCap ? 'rgba(8, 153, 129, 0.16)' : 'rgba(242, 54, 69, 0.16)';
  const areaPts = `0,${h} ${pts} ${w},${h}`;

  return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" preserveAspectRatio="none">
    <line x1="0" y1="${baseY}" x2="${w}" y2="${baseY}" stroke="#2A2E39" stroke-dasharray="3,3" stroke-width="1"/>
    <polygon points="${areaPts}" fill="${fill}"/>
    <polyline points="${pts}" fill="none" stroke="${stroke}" stroke-width="1.6"/>
  </svg>`;
}

export interface StrategyDrawerController {
  setFeedStatus(status: LiveFeedStatus, detail: string): void;
  scheduleRefresh(): void;
  refreshBacktest(): Promise<void>;
}

export function mountStrategyDrawer(
  container: HTMLElement,
  resizer: HTMLElement,
  workspace: VelaWorkspace
): StrategyDrawerController {
  const chartTools = workspace.root.querySelector<HTMLElement>('.vela-widget-bottombar');
  let activeTab: DrawerTab = 'tester';
  let collapsed = container.classList.contains('collapsed');
  let selectedStrategyKey: 'ema21' | 'ema26' = 'ema21';
  let tradeFilter: 'all' | 'win' | 'loss' = 'all';
  let dateRangePreset: 'all' | '3y' | '1y' | '6m' = 'all';

  let customParams = {
    emaExit: 52,
    delayBars: 25,
    h4DifThreshold: 1500,
    stopLossOffset: 300,
    pivotLookback: 10,
  };

  let res21: BacktestResult | null = null;
  let res26: BacktestResult | null = null;
  let manifest: DatasetManifest | null = null;
  let syncing = false;
  let syncError = false;
  let syncText = import.meta.env.DEV ? '页面在前台时每分钟自动检查；回放期间暂停' : 'SPX / NQ 前台每 30 秒检查 Yahoo 行情，报价时间为德国时间';
  let nextCheck = Date.now() + 8_000;
  let refreshTimer: number | undefined;
  const pendingArchives = new Set<string>();
  let editorPresetId = STRATEGY_PRESETS[0].id;
  let editorCode = STRATEGY_PRESETS[0].code;
  let editorMsg = { kind: '' as '' | 'ok' | 'err', text: '点击“编译并运行到图表”即可通过 PineTS 在当前 K 线图执行并打标' };
  let feedStatus: { status: LiveFeedStatus; detail: string } = {
    status: 'ws',
    detail: 'BTCUSDT 1h · 正在连接 Binance 实时流',
  };

  function showStatus() {
    const pill = container.querySelector<HTMLElement>('.tv-status-pill');
    if (!pill) return;
    const { chart, symbol, timeframe } = workspace.active;
    const ticker = chart.data.resolve(symbol)?.ticker;
    const tf = timeframeLabel(timeframe);
    const gold = manifest?.xau;
    let { status, detail } = feedStatus;
    if (ticker === 'XAUUSD' && gold && manifest) {
      const daily = archiveKey(ticker, timeframe, manifest) === 'XAU:1D';
      const quote = gold.quote;
      const last = daily ? '日线' : `历史至 ${gold.timeframes['5'].endUtc.slice(0, 10)}`;
      detail = `XAU ${tf} · ${last}` + (quote ? ` · 买/卖 ${quote.bid} / ${quote.ask} · ${germanTime(Date.parse(quote.time))}` : '');
      status = 'delayed';
    } else if ((ticker === 'NQ1!' || ticker === 'NQ=F') && !detail.startsWith('NQ ·')) {
      detail = `NQ1! ${tf} · ${tf.endsWith('s') ? '本地秒线档案' : 'Yahoo 延迟行情'}`;
      status = 'delayed';
    }
    pill.title = detail;
    pill.innerHTML = `<span class="tv-status-dot ${status === 'delayed' || status === 'offline' ? 'delayed' : ''}"></span><span>${escapeHtml(detail)}</span>`;
  }

  function showSync() {
    const btn = container.querySelector<HTMLButtonElement>('[data-refresh]');
    if (btn) {
      btn.disabled = syncing;
      btn.textContent = syncing ? '同步中…' : syncError ? '同步异常' : '更新行情';
      btn.title = syncText;
      btn.classList.toggle('error', syncError);
    }
    const message = container.querySelector<HTMLElement>('[data-sync-text]');
    if (message) message.textContent = syncText;
    showStatus();
  }

  function replaying() {
    return workspace.root.querySelector('.tv-replay') || workspace.cells().some(c => c.chart.replay.state.active);
  }

  function scheduleRefresh() {
    if (!import.meta.env.DEV) return;
    window.clearTimeout(refreshTimer);
    if (!syncing && !document.hidden && !replaying()) {
      refreshTimer = window.setTimeout(() => void refreshMarkets(false), Math.max(0, nextCheck - Date.now()));
    }
  }

  async function refreshMarkets(manual: boolean) {
    if (syncing || replaying() || (!manual && document.hidden)) return;
    syncing = true;
    syncError = false;
    syncText = '正在检查 Binance、Yahoo、黄金日线及 Swissquote 报价…';
    showSync();
    try {
      const res = await fetch('/api/market-refresh', { method: 'POST', headers: { 'X-MACD-Refresh': '1' } });
      const result = await res.json();
      if (!res.ok) throw new Error(result.error || `HTTP ${res.status}`);
      if (typeof result.checkedAt !== 'string' || !Array.isArray(result.changed) || !result.errors) {
        throw new Error('行情服务返回格式错误');
      }
      const errors = Object.entries(result.errors).map(([key, error]) => `${key}: ${error}`);
      if (!replaying()) {
        const fresh = await reloadArchives();
        manifest = fresh.manifest;
        for (const key of fresh.changed) pendingArchives.add(key);
        if (activeTab === 'data') render();
        const failed = new Set<string>();
        await Promise.all(workspace.cells().map(async cell => {
          const { chart, symbol, timeframe } = cell;
          const ticker = chart.data.resolve(symbol)?.ticker;
          const key = ticker && archiveKey(ticker, timeframe, fresh.manifest);
          if (!ticker || !key || !pendingArchives.has(key) || replaying()) return;
          if (ticker === 'BTCUSDT' && !manual) return; // Binance already streams into the live chart.
          try {
            // Vela can turn a failed fetch into a cached chart. Check the new file before replacing the old view.
            const latest = await getArchiveBars(ticker, timeframe, { limit: 1 });
            if (!latest?.length) throw new Error('没有可用 K 线');
            if (replaying() || workspace.cell(cell.id) !== cell || cell.symbol !== symbol || cell.timeframe !== timeframe) return;
            const range = chart.getVisibleRange();
            const last = chart.replay.bounds?.last;
            const scrolled = range && last && range.to < last;
            await chart.setMarket({ force: true, visibleRange: scrolled ? range : undefined });
          } catch (error) {
            if (!failed.has(key)) errors.push(`${key}: ${error instanceof Error ? error.message : String(error)}`);
            failed.add(key);
          }
        }));
        if (!replaying()) for (const key of pendingArchives) if (!failed.has(key)) pendingArchives.delete(key);
      }
      syncError = errors.length > 0;
      const checked = germanTime(Date.parse(result.checkedAt));
      syncText = `${checked} · ` + (syncError ? `更新异常，保留原行情 · ${errors.join('；')}`
        : result.changed.length ? `已更新 ${result.changed.join('、')}` : '已检查，暂无新行情');
      if (manual && !replaying()) workspace.toast(syncText, syncError ? 'error' : 'success');
    } catch (error) {
      syncError = true;
      syncText = `同步失败：${error instanceof Error ? error.message : String(error)}`;
      if (manual && !replaying()) workspace.toast(syncText, 'error');
      console.error(syncText);
    } finally {
      syncing = false;
      showSync();
      nextCheck = replaying() ? 0 : Date.now() + 60_000;
      scheduleRefresh();
    }
  }

  // Drag resizer
  let dragging = false;
  let dragStartY = 0;
  let dragStartH = 270;

  resizer.addEventListener('mousedown', (e) => {
    if (collapsed) return;
    dragging = true;
    dragStartY = e.clientY;
    dragStartH = container.getBoundingClientRect().height;
    resizer.classList.add('dragging');
    document.body.style.cursor = 'row-resize';
  });

  window.addEventListener('mousemove', (e) => {
    if (!dragging) return;
    const delta = dragStartY - e.clientY;
    const nextH = Math.max(120, Math.min(window.innerHeight * 0.72, dragStartH + delta));
    container.style.height = `${Math.round(nextH)}px`;
    workspace.resize();
  });

  window.addEventListener('mouseup', () => {
    if (!dragging) return;
    dragging = false;
    resizer.classList.remove('dragging');
    document.body.style.cursor = '';
    workspace.resize();
  });

  function computeStartMs(): number {
    const now = Date.now();
    if (dateRangePreset === '6m') return now - 180 * 86_400_000;
    if (dateRangePreset === '1y') return now - 365 * 86_400_000;
    if (dateRangePreset === '3y') return now - 3 * 365 * 86_400_000;
    return Date.UTC(2022, 0, 1);
  }

  async function refreshBacktest(): Promise<void> {
    try {
      const [bars1h, bars4h] = await Promise.all([getFullBtcSeries('60'), getFullBtcSeries('240')]);
      const common: Omit<StrategyParams, 'emaEntry'> = {
        emaExit: customParams.emaExit,
        macdFast: 12,
        macdSlow: 26,
        macdSignal: 9,
        delayBars: customParams.delayBars,
        h4DifThreshold: customParams.h4DifThreshold,
        stopLossOffset: customParams.stopLossOffset,
        pivotLookback: customParams.pivotLookback,
        initialCapital: 1000,
        orderCash: 20000,
        commissionPct: 0.1,
        startTimeMs: computeStartMs(),
      };
      res21 = runMacdEmaBacktest(bars1h, bars4h, { ...common, emaEntry: 21 });
      res26 = runMacdEmaBacktest(bars1h, bars4h, { ...common, emaEntry: 26 });
      render();
    } catch (err) {
      console.error('Backtest error:', err);
    }
  }

  async function applyPineToChart(code: string, label: string): Promise<void> {
    try {
      const chart = workspace.chart;
      const result = await chart.runIndicator(code, { language: 'pine' });
      if (!result.ok) {
        const msg = result.error instanceof Error ? result.error.message : String(result.error ?? '编译失败');
        editorMsg = { kind: 'err', text: `编译失败: ${msg}` };
        workspace.toast(`Pine 编译失败: ${msg}`, 'error');
      } else {
        editorMsg = { kind: 'ok', text: `已成功加载到图表: ${label}` };
        workspace.toast(`已加载策略到图表: ${label}`, 'success');
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      editorMsg = { kind: 'err', text: `运行异常: ${msg}` };
      workspace.toast(`运行异常: ${msg}`, 'error');
    }
    render();
  }

  function jumpToTrade(trade: TradeRecord): void {
    const cell = workspace.active;
    if (cell.symbol !== 'BTC:BTCUSDT' && cell.symbol !== 'BTCUSDT') {
      cell.setSymbol('BTC:BTCUSDT');
    }
    if (cell.timeframe !== '60') {
      cell.setTimeframe('60');
    }
    const padBefore = 48 * 3_600_000;
    const padAfter = 72 * 3_600_000;
    window.setTimeout(() => {
      workspace.chart.setVisibleRange({
        from: trade.entryTime - padBefore,
        to: Math.max(trade.exitTime, trade.entryTime) + padAfter,
      });
    }, 180);
    workspace.toast(
      `已定位交易 #${trade.id} (${trade.reason} ${fmtPct(trade.pnlPct)})`,
      trade.pnlCash >= 0 ? 'success' : 'info'
    );
  }

  function jumpToEra(symbol: string, timeframe: string, fromIso: string, toIso: string, label: string): void {
    const cell = workspace.active;
    cell.setSymbol(symbol);
    cell.setTimeframe(timeframe);
    const from = Date.parse(fromIso);
    const to = Date.parse(toIso);
    window.setTimeout(() => {
      workspace.chart.setVisibleRange({ from, to });
    }, 260);
    workspace.toast(`已跳转到 ${label}`, 'info');
  }

  function exportWorkspaceJson(): void {
    const state = workspace.getState();
    const blob = new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `macd-workspace-annotations-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
    workspace.toast('已导出当前画线标注与工作区配置 JSON', 'success');
  }

  function importWorkspaceJson(): void {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'application/json,.json';
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) return;
      try {
        const parsed = JSON.parse(await file.text());
        prepareLayout(parsed);
        workspace.applyState(parsed);
        workspace.toast('已成功恢复画线标注与工作区状态', 'success');
      } catch (err) {
        workspace.toast(`导入失败: ${err instanceof Error ? err.message : String(err)}`, 'error');
      }
    };
    input.click();
  }

  function renderStrategyCard(
    key: 'ema21' | 'ema26',
    title: string,
    badge: string,
    res: BacktestResult | null
  ): string {
    const isSel = selectedStrategyKey === key;
    if (!res) {
      return `<div class="tv-strategy-card"><div class="tv-card-title">${escapeHtml(title)}</div><div class="tv-info-line">正在基于全历史 1H/4H 数据计算回测...</div></div>`;
    }
    const retCls = res.returnPct >= 0 ? 'tv-pos' : 'tv-neg';
    const pnlCls = res.netProfitCash >= 0 ? 'tv-pos' : 'tv-neg';
    return `
      <div class="tv-strategy-card ${isSel ? 'selected' : ''}" data-select-card="${key}">
        <div class="tv-card-head">
          <div class="tv-card-title">
            <span>${escapeHtml(title)}</span>
            <span class="tv-badge">${escapeHtml(badge)}</span>
          </div>
          <div style="display:flex;gap:6px;">
            <button class="tv-btn-secondary" data-view-trades="${key}">交易明细 (${res.totalClosedTrades})</button>
            <button class="tv-btn-primary" data-load-pine="${key}">加载到图表</button>
          </div>
        </div>
        <div class="tv-kpi-row">
          <div class="tv-kpi">
            <span class="tv-kpi-label">净收益 (每单20k)</span>
            <span class="tv-kpi-val ${pnlCls}">${fmtMoney(res.netProfitCash)}</span>
          </div>
          <div class="tv-kpi">
            <span class="tv-kpi-label">累计收益率</span>
            <span class="tv-kpi-val ${retCls}">${fmtPct(res.returnPct)}</span>
          </div>
          <div class="tv-kpi">
            <span class="tv-kpi-label">胜率</span>
            <span class="tv-kpi-val">${res.winRatePct.toFixed(1)}%</span>
          </div>
          <div class="tv-kpi">
            <span class="tv-kpi-label">盈亏比 PF</span>
            <span class="tv-kpi-val">${res.profitFactor.toFixed(2)}</span>
          </div>
          <div class="tv-kpi">
            <span class="tv-kpi-label">最大回撤 (相对单仓)</span>
            <span class="tv-kpi-val tv-neg">-${Math.round(res.maxDrawdownCash).toLocaleString()} (${res.maxDrawdownPct.toFixed(1)}%)</span>
          </div>
        </div>
        <div class="tv-sparkline-wrap">${renderEquitySvg(res.equityCurve, res.params.initialCapital)}</div>
      </div>
    `;
  }

  function renderTesterTab(): string {
    const testedBars = res21 ? `${res21.barsTested.toLocaleString()} 根 1H K线 (${fmtDateTime(res21.startMs).slice(0, 10)} ~ ${fmtDateTime(res21.endMs).slice(0, 10)})` : '加载中...';
    return `
      <div class="tv-controls-row">
        <label class="tv-field">回测区间
          <select id="bt-range">
            <option value="all" ${dateRangePreset === 'all' ? 'selected' : ''}>2022 年起 · 1H</option>
            <option value="3y" ${dateRangePreset === '3y' ? 'selected' : ''}>近 3 年</option>
            <option value="1y" ${dateRangePreset === '1y' ? 'selected' : ''}>近 1 年</option>
            <option value="6m" ${dateRangePreset === '6m' ? 'selected' : ''}>近 6 个月</option>
          </select>
        </label>
        <label class="tv-field">出场 EMA
          <input id="bt-ema-exit" type="number" min="10" max="200" value="${customParams.emaExit}" />
        </label>
        <label class="tv-field">延迟确认K线
          <input id="bt-delay" type="number" min="1" max="100" value="${customParams.delayBars}" />
        </label>
        <label class="tv-field">4H DIF上限
          <input id="bt-h4dif" type="number" step="100" value="${customParams.h4DifThreshold}" />
        </label>
        <label class="tv-field">止损偏移(点)
          <input id="bt-sl" type="number" step="50" value="${customParams.stopLossOffset}" />
        </label>
        <button id="bt-rerun" class="tv-btn-primary">重新回测</button>
        ${import.meta.env.DEV ? '<a class="tv-btn-secondary" target="_blank" rel="noopener" href="/momentum-review.html">BTC / NQ 动态主级别回测单子</a>' : ''}
        <span style="margin-left:auto;font-size:11px;color:#787B86;">样本: ${escapeHtml(testedBars)}</span>
      </div>
      <div class="tv-compare-grid">
        ${renderStrategyCard('ema21', 'EMA 21 / 52 + MACD 线段突破', '原版 MACD.pine', res21)}
        ${renderStrategyCard('ema26', 'EMA 26 / 52 + MACD 线段突破', '均线组对比', res26)}
      </div>
    `;
  }

  function renderTradesTab(): string {
    const activeRes = selectedStrategyKey === 'ema21' ? res21 : res26;
    const allTrades = activeRes ? [...activeRes.trades].reverse() : [];
    const filtered = allTrades.filter((t) => {
      if (tradeFilter === 'win') return t.pnlCash > 0;
      if (tradeFilter === 'loss') return t.pnlCash <= 0;
      return true;
    });
    const shown = filtered.slice(0, 300);

    const rows = shown
      .map(
        (t) => `
      <tr data-trade-id="${t.id}">
        <td>#${t.id}</td>
        <td>${fmtDateTime(t.entryTime)}</td>
        <td>$${t.entryPrice.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 2 })}</td>
        <td>${fmtDateTime(t.exitTime)}</td>
        <td>$${t.exitPrice.toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 2 })}</td>
        <td>${t.qtyRatio === 0.5 ? '50%' : '100%'} · ${escapeHtml(t.reason)}</td>
        <td class="${t.pnlPct >= 0 ? 'tv-pos' : 'tv-neg'}">${fmtPct(t.pnlPct)}</td>
        <td class="${t.pnlCash >= 0 ? 'tv-pos' : 'tv-neg'}">${fmtMoney(t.pnlCash)}</td>
      </tr>
    `
      )
      .join('');

    return `
      <div class="tv-controls-row">
        <label class="tv-field">查看策略
          <select id="tr-strategy">
            <option value="ema21" ${selectedStrategyKey === 'ema21' ? 'selected' : ''}>EMA 21 / 52 (原版)</option>
            <option value="ema26" ${selectedStrategyKey === 'ema26' ? 'selected' : ''}>EMA 26 / 52 (均线组对比)</option>
          </select>
        </label>
        <label class="tv-field">筛选
          <select id="tr-filter">
            <option value="all" ${tradeFilter === 'all' ? 'selected' : ''}>全部 (${allTrades.length})</option>
            <option value="win" ${tradeFilter === 'win' ? 'selected' : ''}>仅盈利</option>
            <option value="loss" ${tradeFilter === 'loss' ? 'selected' : ''}>仅亏损</option>
          </select>
        </label>
        <span style="font-size:11px;color:#787B86;">点击任意交易行，图表将自动跳转到对应 1H K 线位置进行复盘（最多展示最近 300 笔）</span>
      </div>
      <table class="tv-table">
        <thead>
          <tr>
            <th>编号</th>
            <th>入场时间 (德国)</th>
            <th>入场价</th>
            <th>出场时间 (德国)</th>
            <th>出场价</th>
            <th>仓位 / 出场类型</th>
            <th>收益率</th>
            <th>净盈亏</th>
          </tr>
        </thead>
        <tbody>${rows || '<tr><td colspan="8" style="color:#787B86;text-align:center;padding:16px;">暂无交易记录</td></tr>'}</tbody>
      </table>
    `;
  }

  function renderEditorTab(): string {
    const presetOptions = STRATEGY_PRESETS.map(
      (p) => `<option value="${p.id}" ${p.id === editorPresetId ? 'selected' : ''}>${escapeHtml(p.name)}</option>`
    ).join('');
    return `
      <div class="tv-editor-layout">
        <div class="tv-controls-row" style="margin-bottom:0;padding-bottom:6px;">
          <label class="tv-field">预设脚本
            <select id="pine-preset">${presetOptions}</select>
          </label>
          <button id="pine-run" class="tv-btn-primary">编译并运行到图表</button>
          <span class="tv-editor-msg ${editorMsg.kind}">${escapeHtml(editorMsg.text)}</span>
        </div>
        <textarea id="pine-source" class="tv-pine-textarea" spellcheck="false">${escapeHtml(editorCode)}</textarea>
      </div>
    `;
  }

  function renderDataTab(): string {
    const btc1d = manifest?.btc.timeframes['1D'];
    const btc4h = manifest?.btc.timeframes['240'];
    const btc1h = manifest?.btc.timeframes['60'];
    const nq = manifest?.nq.timeframes;
    const gold = manifest?.xau;
    const quote = gold?.quote;
    const nqCoverage = ['1D', '60', '15', '5', '2', '1', '1S'].map((tf) => {
      const data = nq?.[tf];
      if (!data?.bars) return '';
      return `<div class="tv-info-line">${timeframeLabel(tf)}: ${data.bars.toLocaleString()} 根 (${escapeHtml(data.startUtc.slice(0, 10))} ~ ${escapeHtml(data.endUtc.slice(0, 10))})</div>`;
    }).join('');
    return `
      <div class="tv-info-card" data-layouts></div>
      <div class="tv-sync-line" role="status"><span data-sync-text>${escapeHtml(syncText)}</span>
        ${import.meta.env.DEV ? '<span>前台每分钟检查 · 回放暂停同步</span>' : ''}</div>
      <div class="tv-info-grid">
        <div class="tv-info-card">
          <h4>BTC 全时间线仓库档案 + Binance 实时流</h4>
          <div class="tv-info-line">创世区块: ${escapeHtml(manifest?.btc.genesisUtc ?? '2009-01-03T00:00:00Z')}（含早期无盘面日记录）</div>
          <div class="tv-info-line">1D 日线: ${btc1d ? `${btc1d.bars.toLocaleString()} 根 (${btc1d.startUtc.slice(0, 10)} ~ ${btc1d.endUtc.slice(0, 10)})` : '已内置'}</div>
          <div class="tv-info-line">4H K线: ${btc4h ? `${btc4h.bars.toLocaleString()} 根 (${btc4h.startUtc.slice(0, 10)} ~ ${btc4h.endUtc.slice(0, 10)})` : '已内置'}</div>
          <div class="tv-info-line">1H K线: ${btc1h ? `${btc1h.bars.toLocaleString()} 根 (${btc1h.startUtc.slice(0, 10)} ~ ${btc1h.endUtc.slice(0, 10)})` : '已内置'}</div>
          <div class="tv-era-buttons">
            <button class="tv-btn-secondary" data-era="2010">2010–2012 早期</button>
            <button class="tv-btn-secondary" data-era="2013">2013 牛市</button>
            <button class="tv-btn-secondary" data-era="2017">2017 周期</button>
            <button class="tv-btn-secondary" data-era="2021">2021 周期</button>
            <button class="tv-btn-secondary" data-era="all-btc">BTC 全部日线 (2010–2026)</button>
          </div>
        </div>
        <div class="tv-info-card">
          <h4>XAUUSD · 现货黄金 / 美元</h4>
          ${gold ? ['1D', '60', '5'].map(tf => {
            const f = gold.timeframes[tf as keyof typeof gold.timeframes];
            return `<div class="tv-info-line">${timeframeLabel(tf)}: ${f.bars.toLocaleString()} 根 (${escapeHtml(f.startUtc.slice(0, 10))} ~ ${escapeHtml(f.endUtc.slice(0, 10))})</div>`;
          }).join('') : '<div class="tv-info-line">暂无黄金档案</div>'}
          ${gold ? `<div class="tv-info-line">历史分时：rescoto · CC0。${escapeHtml(gold.dailyFrom.slice(0, 10))} 起日线由新浪 XAU 续接，不补造分时或成交量。</div>
          <div class="tv-info-line tv-quote">${quote ? `Swissquote 买 / 卖 ${quote.bid} / ${quote.ask} · ${germanTime(Date.parse(quote.time))}` : '未取得 Swissquote 报价'}（不合成 K 线）</div>
          <div class="tv-era-buttons">
            <button class="tv-btn-secondary" data-era="xau-1D">黄金日线</button>
            <button class="tv-btn-secondary" data-era="xau-60">历史 1h</button>
            <button class="tv-btn-secondary" data-era="xau-5">历史 5m</button>
          </div>` : ''}
        </div>
        <div class="tv-info-card">
          <h4>NQ1! 纳指期货数据源说明 (CME NQ=F)</h4>
          ${nqCoverage || '<div class="tv-info-line">暂无 NQ 数据清单</div>'}
          <div class="tv-info-line">其余周期由更短的 K 线合成。${nq?.['1S']?.bars ? '秒线使用本地导入数据。' : 'Yahoo 最细为 1m，秒线需导入真实 1s 数据。'}</div>
          <div class="tv-info-line" style="color:#f59e0b;margin-top:4px;">NQ 为延迟历史档案，不含 CME 实时行情。</div>
          <div class="tv-era-buttons">
            <button class="tv-btn-secondary" data-era="nq-1d">切到 CME:NQ1! 日线</button>
            <button class="tv-btn-secondary" data-era="nq-1h">切到 CME:NQ1! 1H</button>
            ${nq?.['1']?.bars ? '<button class="tv-btn-secondary" data-era="nq-1m">切到 CME:NQ1! 1m</button>' : ''}
            <button class="tv-btn-secondary" data-era="btc-1h">切回 BTC:BTCUSDT 1H</button>
          </div>
        </div>
        <div class="tv-info-card">
          <h4>SPX · 24 小时滚动（盘中现货 / 盘外 ES 折算）</h4>
          <div class="tv-info-line">淡紫色为美股常规时段（4 小时以下周期显示）。盘外用 ES 期货减去当天实测的基差，折算到 SPX 点位，开收盘不跳空；基差变化（含季度换月）落在纽约 17:00–18:00 停盘间隙。价格与 MACD 使用同一条滚动序列。缺少 ES 的早期区间仅显示现货。2024-01-02 起，分钟档案来自 thillsss / SPX-MES-VIX-data，近期和日线来自 Yahoo。2024-05-30 缺 77 分钟，2026-02-23 缺 5 分钟，未插值。</div>
          <button class="tv-btn-secondary" data-spx-full>加载当前周期至 2024 年（SPX）</button><div class="tv-info-line" data-spx-result role="status"></div>
        </div>
        <div class="tv-info-card">
          <h4>QQQ · 币安代币化美股 ETF</h4>
          <div class="tv-info-line">QQQBUSDT 自 2026-06-30 起，1m 到 1d 全部来自币安现货。24/7 交易，实时更新，无需服务器。</div>
          <div class="tv-info-line" style="color:#f59e0b;margin-top:4px;">代币价格跟踪 ETF，不是交易所成交价；流动性薄，许多 1 分钟 K 线开高低收相同（该分钟无成交）。没有 2022 年数据。</div>
          <div class="tv-era-buttons">
            <button class="tv-btn-secondary" data-era="stock-QQQBUSDT">切到 QQQ 1m</button>
          </div>
        </div>
        <div class="tv-info-card">
          <h4>画线标注 & 工作区备份</h4>
          <div class="tv-info-line">左侧提供 79 种 TradingView 风格画线/测量/磁吸标注工具，自动保存在浏览器本地存储。</div>
          <div class="tv-info-line">也可随时将当前画线、布局、指标参数导出为 JSON 备份或跨设备恢复：</div>
          <div class="tv-era-buttons">
            <button id="export-ws-json" class="tv-btn-primary">导出标注 JSON</button>
            <button id="import-ws-json" class="tv-btn-secondary">导入标注 JSON</button>
          </div>
        </div>
      </div>
    `;
  }

  function render(): void {
    if (!chartTools) throw new Error('Missing Vela clock and chart settings');
    let bodyHtml = '';
    if (activeTab === 'tester') bodyHtml = renderTesterTab();
    else if (activeTab === 'trades') bodyHtml = renderTradesTab();
    else if (activeTab === 'editor') bodyHtml = renderEditorTab();
    else if(activeTab==='layouts') bodyHtml='<div class="tv-info-card" data-layouts></div>';
    else bodyHtml = renderDataTab();

    container.classList.toggle('collapsed', collapsed);
    container.innerHTML = `
      <div class="tv-drawer-header">
        <div class="tv-drawer-tabs">
          <button class="tv-tab-btn ${activeTab === 'layouts' ? 'active' : ''}" data-tab="layouts">布局</button>
          <button class="tv-tab-btn ${activeTab === 'tester' ? 'active' : ''}" data-tab="tester" aria-label="策略测试器 (EMA21 vs EMA26)"><span class="wide-tab">策略测试器 (EMA21 vs EMA26)</span><span class="small-tab">策略</span></button>
          <button class="tv-tab-btn ${activeTab === 'trades' ? 'active' : ''}" data-tab="trades" aria-label="交易列表"><span class="wide-tab">交易列表</span><span class="small-tab">交易</span></button>
          <button class="tv-tab-btn ${activeTab === 'editor' ? 'active' : ''}" data-tab="editor" aria-label="Pine 编辑器"><span class="wide-tab">Pine 编辑器</span><span class="small-tab">Pine</span></button>
          <button class="tv-tab-btn ${activeTab === 'data' ? 'active' : ''}" data-tab="data" aria-label="全历史数据 & 标注"><span class="wide-tab">全历史数据 & 标注</span><span class="small-tab">数据</span></button>
        </div>
        <div class="tv-drawer-header-right">
          <span class="tv-status-pill"></span>
          ${import.meta.env.DEV ? '<button data-refresh class="tv-btn-secondary">更新行情</button>' : ''}
          <button id="drawer-toggle-btn" class="tv-icon-btn" aria-expanded="${!collapsed}" title="${collapsed ? '展开底部面板' : '折叠底部面板'}">
            ${collapsed ? '▲ 展开' : '▼ 折叠'}
          </button>
        </div>
      </div>
      <div class="tv-drawer-body">${bodyHtml}</div>
    `;

    // Move the live controls, not a copy: Vela owns the clock, timezone menu and active chart.
    container.querySelector('#drawer-toggle-btn')!.before(chartTools);
    showSync();
    bindEvents();
  }

  function bindEvents(): void {
    container.querySelector('[data-refresh]')?.addEventListener('click', () => void refreshMarkets(true));
    container.querySelectorAll<HTMLButtonElement>('[data-tab]').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeTab = btn.dataset.tab as DrawerTab;
        if (collapsed) {
          collapsed = false;
          window.setTimeout(() => workspace.resize(), 30);
        }
        render();
      });
    });

    container.querySelector('#drawer-toggle-btn')?.addEventListener('click', () => {
      collapsed = !collapsed;
      render();
      window.setTimeout(() => workspace.resize(), 30);
    });

    if (activeTab === 'tester') {
      const readControls = () => {
        const rangeEl = container.querySelector<HTMLSelectElement>('#bt-range');
        if (rangeEl) dateRangePreset = rangeEl.value as typeof dateRangePreset;
        const exitEl = container.querySelector<HTMLInputElement>('#bt-ema-exit');
        const delayEl = container.querySelector<HTMLInputElement>('#bt-delay');
        const h4El = container.querySelector<HTMLInputElement>('#bt-h4dif');
        const slEl = container.querySelector<HTMLInputElement>('#bt-sl');
        if (exitEl) customParams.emaExit = Math.max(5, Number(exitEl.value) || 52);
        if (delayEl) customParams.delayBars = Math.max(1, Number(delayEl.value) || 25);
        if (h4El) customParams.h4DifThreshold = Number(h4El.value) || 1500;
        if (slEl) customParams.stopLossOffset = Math.max(0, Number(slEl.value) || 300);
      };

      container.querySelector('#bt-rerun')?.addEventListener('click', () => {
        readControls();
        void refreshBacktest();
      });
      container.querySelector('#bt-range')?.addEventListener('change', () => {
        readControls();
        void refreshBacktest();
      });

      container.querySelectorAll<HTMLButtonElement>('[data-view-trades]').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          selectedStrategyKey = btn.dataset.viewTrades as 'ema21' | 'ema26';
          activeTab = 'trades';
          render();
        });
      });

      container.querySelectorAll<HTMLButtonElement>('[data-load-pine]').forEach((btn) => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const key = btn.dataset.loadPine as 'ema21' | 'ema26';
          selectedStrategyKey = key;
          const preset = STRATEGY_PRESETS.find((p) => p.id === (key === 'ema21' ? 'ema21-52' : 'ema26-52'))!;
          editorPresetId = preset.id;
          editorCode = preset.code;
          void applyPineToChart(preset.code, preset.shortName);
        });
      });
    }

    if (activeTab === 'trades') {
      container.querySelector<HTMLSelectElement>('#tr-strategy')?.addEventListener('change', (e) => {
        selectedStrategyKey = (e.target as HTMLSelectElement).value as 'ema21' | 'ema26';
        render();
      });
      container.querySelector<HTMLSelectElement>('#tr-filter')?.addEventListener('change', (e) => {
        tradeFilter = (e.target as HTMLSelectElement).value as typeof tradeFilter;
        render();
      });
      container.querySelectorAll<HTMLTableRowElement>('tr[data-trade-id]').forEach((row) => {
        row.addEventListener('click', () => {
          const id = Number(row.dataset.tradeId);
          const list = (selectedStrategyKey === 'ema21' ? res21 : res26)?.trades ?? [];
          const found = list.find((t) => t.id === id);
          if (found) jumpToTrade(found);
        });
      });
    }

    if (activeTab === 'editor') {
      const textarea = container.querySelector<HTMLTextAreaElement>('#pine-source');
      textarea?.addEventListener('input', () => {
        editorCode = textarea.value;
      });
      container.querySelector<HTMLSelectElement>('#pine-preset')?.addEventListener('change', (e) => {
        const id = (e.target as HTMLSelectElement).value;
        const found = STRATEGY_PRESETS.find((p) => p.id === id);
        if (found) {
          editorPresetId = found.id;
          editorCode = found.code;
          render();
        }
      });
      container.querySelector('#pine-run')?.addEventListener('click', () => {
        if (textarea) editorCode = textarea.value;
        const preset = STRATEGY_PRESETS.find((p) => p.id === editorPresetId);
        void applyPineToChart(editorCode, preset?.shortName ?? '自定义 Pine 脚本');
      });
    }

    if (activeTab==='layouts'||activeTab==='data') mountLayouts(container.querySelector<HTMLElement>('[data-layouts]')!,workspace);
    if (activeTab === 'data') {
      container.querySelector('[data-spx-full]')?.addEventListener('click',async()=>{
        const cell=workspace.active;
        const result=container.querySelector<HTMLElement>('[data-spx-result]')!;
        result.textContent='正在载入历史分钟档案…';
        const timeframe=cell.timeframe.endsWith('S')?'1':cell.timeframe;
        const depth=Math.ceil((Date.now()-Date.UTC(2024,0,1))/86400000)*Math.ceil(390/(Number(timeframe)||390));
        try {
          await cell.chart.setMarket({symbol:'CBOE:SPX',timeframe,bars:depth});
          await cell.chart.historyComplete();
          const first=cell.chart.replay.bounds?.first;
          if(cell.chart.market.symbol!=='CBOE:SPX'||!first) throw Error();
          result.textContent='已加载至 '+new Date(first).toISOString().slice(0,10)+'。可在回放日历中定位日期。';
          cell.chart.setVisibleRange({from:Math.max(first,Date.UTC(2024,0,1)),to:Date.now()});
        } catch {result.textContent='SPX 历史加载失败';}
      });
      container.querySelectorAll<HTMLButtonElement>('[data-era]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const era = btn.dataset.era;
          if (era === '2010') jumpToEra('BTC:BTCUSDT', '1D', '2010-08-18T00:00:00Z', '2012-12-31T00:00:00Z', 'BTC 2010–2012 早期');
          else if (era === '2013') jumpToEra('BTC:BTCUSDT', '1D', '2013-01-01T00:00:00Z', '2014-06-01T00:00:00Z', 'BTC 2013 牛市');
          else if (era === '2017') jumpToEra('BTC:BTCUSDT', '1D', '2017-01-01T00:00:00Z', '2018-06-01T00:00:00Z', 'BTC 2017 周期');
          else if (era === '2021') jumpToEra('BTC:BTCUSDT', '1D', '2020-10-01T00:00:00Z', '2022-06-01T00:00:00Z', 'BTC 2021 周期');
          else if (era === 'all-btc') jumpToEra('BTC:BTCUSDT', '1D', '2010-08-18T00:00:00Z', new Date().toISOString(), 'BTC 2010–至今 全部日线');
          else if (era === 'nq-1d') jumpToEra('CME:NQ1!', '1D', '2018-01-01T00:00:00Z', new Date().toISOString(), 'CME NQ1! 日线');
          else if (era === 'nq-1h' || era === 'nq-1m') {
            const tf = era === 'nq-1m' ? '1' : '60';
            workspace.active.setSymbol('CME:NQ1!');
            workspace.active.setTimeframe(tf);
            workspace.toast(`已切换到 CME:NQ1! ${timeframeLabel(tf)}`, 'info');
          } else if (era?.startsWith('stock-')) {
            workspace.active.setSymbol(`BINANCE:${era.slice(6)}`);
            workspace.active.setTimeframe('1');
          } else if (era?.startsWith('xau-')) {
            workspace.active.setSymbol('SPOT:XAUUSD');
            workspace.active.setTimeframe(era.slice(4));
          } else if (era === 'btc-1h') {
            workspace.active.setSymbol('BTC:BTCUSDT');
            workspace.active.setTimeframe('60');
            workspace.toast('已切回 BTC:BTCUSDT 1H (Binance 实时)', 'info');
          }
        });
      });

      container.querySelector('#export-ws-json')?.addEventListener('click', exportWorkspaceJson);
      container.querySelector('#import-ws-json')?.addEventListener('click', importWorkspaceJson);
    }
  }

  void loadManifest().then((m) => {
    manifest = m;
    render();
  }).catch(error => {
    syncError = true;
    syncText = `读取行情清单失败：${error instanceof Error ? error.message : String(error)}`;
    showSync();
    workspace.toast(syncText, 'error');
  });

  workspace.on('cell:active', showStatus);
  workspace.on('state:changed', showStatus);
  if (import.meta.env.DEV) {
    scheduleRefresh();
    document.addEventListener('visibilitychange', scheduleRefresh);
  }

  render();
  void refreshBacktest();

  return {
    scheduleRefresh,
    setFeedStatus(status: LiveFeedStatus, detail: string) {
      if (status !== 'delayed' || / CES?T$/.test(detail)) feedStatus = { status, detail };
      showStatus();
    },
    refreshBacktest,
  };
}
