import { registerLocale, timeframeToMs, type OHLCV } from '@luxalgo/vela';
import zhHans from '@luxalgo/vela/locales/zh-Hans';
import { VelaWorkspace } from '@luxalgo/vela/workspace';
import { PineWorkerEngine } from '@luxalgo/vela-pinets';
import { normalizeTimeframe } from '../providers/fullHistoryProvider';
import { CLASSIC_MACD_PINE, PRICE_EMA } from '../strategies/presets';
import { tvDarkTheme } from '../theme/tvTheme';

interface ReviewPanel {
  lv: string;
  role: string;
  ohlc: string;
  marks: { t: number }[];
}

interface ReviewMarker {
  t: number;
  label: string;
  color: string;
}

const MINUTE = 60_000;

async function snapshot(panel: ReviewPanel): Promise<OHLCV[]> {
  const bytes = Uint8Array.from(atob(panel.ohlc), c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  const rows: unknown = await new Response(stream).json();
  if (!Array.isArray(rows) || !rows.length) throw new Error(`${panel.lv} 缺少复盘 K 线`);
  return rows.map((row, i) => {
    if (!Array.isArray(row) || row.length !== 5 || !row.every(Number.isFinite) || (i && row[0] <= rows[i - 1][0])) {
      throw new Error(`${panel.lv} 复盘 K 线格式或顺序错误`);
    }
    const [time, open, high, low, close] = row;
    return { time: time * MINUTE, open, high, low, close };
  });
}

// Frame each resolution by bar count. A shared wall-clock range would squash
// the nested wave or leave just one weekly candle.
function focusRange(data: OHLCV[], panel: ReviewPanel, time: number, interval: number) {
  const next = data.findIndex(b => b.time > time);
  const index = next < 0 ? data.length - 1 : next - 1;
  if (index < 0) throw new Error(`${panel.lv} 不覆盖复盘时刻`);
  const first = panel.marks[0];
  const start = first ? data.findIndex(b => b.time >= first.t * MINUTE) : index;
  const back = Math.min(index, 256, Math.max(96, index - start + 12));
  const end = index + Math.ceil(back / 3);
  const last = data[data.length - 1];
  const to = data[end]?.time ?? last.time + (end - data.length + 1) * interval;
  return { from: data[index - back].time, to: Math.max(to, time + interval) };
}

export async function mountMomentumReview(
  host: HTMLElement, market: 'BTC' | 'NQ', panels: ReviewPanel[], focus: number, markers: ReviewMarker[],
): Promise<() => void> {
  if (panels.length !== 4 || new Set(panels.map(p => p.lv)).size !== 4) throw new Error('需要四个不同的复盘级别');
  const cells = await Promise.all(panels.map(async panel => {
    const timeframe = normalizeTimeframe(panel.lv);
    const data = await snapshot(panel);
    const visibleRange = focusRange(data, panel, focus * MINUTE, timeframeToMs(timeframe));
    return { timeframe, data, visibleRange };
  }));

  registerLocale(zhHans);
  const workspace = new VelaWorkspace(host, {
    layout: '4',
    cells: Object.fromEntries(cells.map((cell, i) => [`panel${i}`, cell])),
    symbol: market === 'BTC' ? 'BTCUSDT' : 'NQ1!',
    theme: tvDarkTheme,
    locale: 'zh-Hans',
    live: false,
    persist: false,
    volume: false,
    currentPriceLine: false,
    statusline: false,
    watermark: false,
    bottombar: false,
    sidebar: false,
    symbolMenuFromKey: false,
    topbar: { left: ['style', 'undo-redo'], right: ['screenshot', 'fullscreen'] },
    engines: { pine: () => new PineWorkerEngine() },
  });
  Object.assign(window, { __VELA_WORKSPACE__: workspace });
  const mounted = workspace.cells();
  await Promise.all(mounted.map(async ({ chart }) => {
    await chart.ready();
    for (const script of [PRICE_EMA.script, CLASSIC_MACD_PINE]) {
      const result = await chart.runIndicator(script, { language: 'pine' });
      if (!result.ok) throw result.error ?? new Error('无法加载复盘均线或 MACD 副图');
    }
  }));
  for (const [i, cell] of mounted.entries()) {
    const { data } = cells[i];
    cell.setIndicatorTitlesVisible(false);
    cell.setIndicatorValuesVisible(false);
    cell.chart.renderer.applyConfig({ priceScale: { priceLabel: false, indicatorValueLabels: false } });
    cell.chart.panes.setHeightWeight('price', 2);
    const panes = cell.chart.panes.list();
    if (!panes.some(p => p.kind === 'study')) throw new Error(`${panels[i].lv} 缺少 MACD 副图`);
    const badge = document.createElement('span');
    badge.className = 'pane-role';
    const icon = document.createElement('img');
    icon.alt = market;
    icon.src = market === 'BTC' ? new URL('../assets/btc.svg', import.meta.url).href : new URL('../assets/nq.svg', import.meta.url).href;
    badge.append(icon, `${panels[i].role} · ${panels[i].lv}`);
    cell.host.appendChild(badge);
    for (const { t, color, label } of markers) {
      const time = t * MINUTE;
      const selected = t === focus;
      if (!selected && (time < data[0].time || time > data[data.length - 1].time)) continue;
      const next = data.findIndex(b => b.time > time);
      const candle = data[next < 0 ? data.length - 1 : next - 1];
      // Vela clips a drawing to its own pane, including vertical lines.
      for (const pane of panes) {
        const line = cell.chart.drawings.add('vline', {
          paneId: pane.id,
          anchors: [{ time, price: pane.kind === 'price' ? candle.open : 0 }],
          style: { lineColor: color, lineWidth: selected ? 2 : 1, lineStyle: selected ? 'dashed' : 'dotted' },
          text: { value: selected && pane.kind === 'price' ? label : '', color, size: 'small', hAlign: 'right', vAlign: 'top' },
        });
        if (!line) throw new Error(`${panels[i].lv} 无法添加校准线`);
        cell.chart.drawings.update(line.id, { locked: true });
      }
    }
  }
  workspace.sync.set('crosshair', true);
  workspace.sync.set('drawings', true);
  const align = () => {
    workspace.maximizeCell(null);
    mounted.forEach((cell, i) => cell.chart.setVisibleRange(cells[i].visibleRange));
  };
  align();
  return align;
}
