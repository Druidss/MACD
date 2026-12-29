import { timeframeToMs, type OHLCV } from '@luxalgo/vela';
import { DatePicker, normalizeDateInput, Popover } from '@luxalgo/vela/ui';
import { barClose, lastOpenClosedBy, type ChartCell, type VelaWorkspace } from '@luxalgo/vela/workspace';
import { archiveStart, bucketStartUtc, getArchiveBars, isCmeFuture, normalizeTimeframe, nqSessionEnd, timeframeLabel } from '../providers/fullHistoryProvider.ts';
import { chartClock, DAY } from './chartClock.ts';

const CONTEXT_BARS = 512;
const PAGE_BARS = 4096;

function usesNqSession(cell: ChartCell, tf: string) {
  const ticker = cell.chart.data.resolve(cell.symbol)?.ticker;
  return ticker && isCmeFuture(ticker) && timeframeToMs(tf) <= DAY;
}

export function replayClose(cell: ChartCell, open: number, tf = cell.timeframe): number {
  const close = barClose(open, tf);
  return usesNqSession(cell, tf) ? Math.min(close, nqSessionEnd(open)) : close;
}

// Vela's grid steps to the earliest nominal close. Insert a session close only
// when it would otherwise be skipped, not when another chart already lands on it.
export function earlierReplayClose(cells: readonly ChartCell[]): number | undefined {
  if (cells.length < 2) return;
  let actual = Infinity, nominal = Infinity;
  for (const cell of cells) {
    const { nextTime } = cell.chart.replay.state;
    if (nextTime === null) continue;
    const tf = cell.chart.market.timeframe;
    nominal = Math.min(nominal, barClose(nextTime, tf));
    actual = Math.min(actual, replayClose(cell, nextTime, tf));
  }
  return actual < nominal ? actual : undefined;
}

// Vela seeks by inclusive opening time. A shortened final candle becomes eligible
// at the session close, not one nominal interval after its opening.
export function replayCut(cell: ChartCell, clock: number, tf = cell.timeframe): number {
  if (tf === '1M') return bucketStartUtc(clock, tf, timeframeToMs(tf)) - 1;
  const cut = lastOpenClosedBy(clock, tf);
  if (!usesNqSession(cell, tf)) return cut;
  const end = nqSessionEnd(tf === '1D' ? Math.floor(clock / DAY) * DAY : cut);
  return end <= clock ? Math.max(cut, end - 1) : cut;
}

export function earliestReplayTime(cell: ChartCell, timeframe = cell.timeframe): number | undefined {
  const { chart, symbol } = cell;
  const ticker = chart.data.resolve(symbol)?.ticker;
  return (ticker ? archiveStart(ticker, timeframe) : undefined) ?? chart.replay.bounds?.first;
}

export async function randomReplayTime(cell: ChartCell, cells: readonly ChartCell[] = [cell]): Promise<number> {
  const { chart, symbol, timeframe } = cell;
  const market = chart.data.resolve(symbol);
  const bounds = chart.replay.bounds;
  if (!market || !bounds) throw new Error('请等待图表行情加载后再随机选点');
  let from = earliestReplayTime(cell)!;
  let to = Math.min(bounds.last - 1, replayCut(cell, Date.now()));
  let firstClose = -Infinity;
  for (const other of cells) {
    if (other === cell) continue;
    const first = earliestReplayTime(other);
    const last = other.chart.replay.bounds?.last;
    if (first === undefined || !last) throw new Error('请等待全部图表行情加载');
    firstClose = Math.max(firstClose, replayClose(other, first));
    from = Math.max(from, lastOpenClosedBy(firstClose, timeframe));
    to = Math.min(to, replayCut(cell, replayClose(other, last) - 1));
  }
  if (to < from) throw new Error('各图没有共同的回放区间，请切换独立回放');

  // Pick a bounded history page, then draw from actual candles, never from missing wall-clock slots.
  const pages = Math.max(1, Math.ceil((to - from) / timeframeToMs(timeframe) / PAGE_BARS));
  const page = Math.floor(Math.random() * pages);
  const span = Math.ceil((to - from + 1) / pages);
  const archive = getArchiveBars(market.ticker, timeframe, {
    from: from + span * page, to: Math.min(to, from + span * (page + 1) - 1),
  });
  const source = chart.data.providerInstance(market.provider);
  const bars = await (archive ?? source?.getBars(market.ticker, timeframe, { to, limit: 1000 }));
  const choices = bars?.filter(b => b.time >= from && b.time <= to && b.low > 0
    && (b.time >= firstClose || replayClose(cell, b.time) >= firstClose)
    && b.high >= Math.max(b.open, b.close) && b.low <= Math.min(b.open, b.close));
  if (!choices?.length) throw new Error('所选区间没有可回放的历史 K 线');
  const margin = Math.min(100, Math.floor(choices.length / 5));
  return choices[margin + Math.floor(Math.random() * (choices.length - margin * 2))].time;
}

export async function replayContext(cell: ChartCell, time: number): Promise<{
  chart: ChartCell['chart']; from: number; data?: OHLCV[];
} | undefined> {
  const { chart, symbol, timeframe } = cell;
  const bounds = chart.replay.bounds;
  const step = timeframeToMs(timeframe);
  if (!bounds || time >= bounds.last || time - CONTEXT_BARS * step >= bounds.first) return;

  const ticker = chart.data.resolve(symbol)?.ticker;
  // Vela otherwise retains every bar between the cut and today (over a million for gold 5m).
  const deep = bounds.first - time > 30_000 * step;
  const ahead = deep ? PAGE_BARS : 0;
  const bars = ticker ? await getArchiveBars(ticker, timeframe, {
    to: time + ahead * step, limit: CONTEXT_BARS + ahead,
  }) : null;
  if ((!bars?.length || bars[0].time > time) && time < bounds.first) {
    throw new Error(`所选日期早于 ${symbol} ${timeframeLabel(timeframe)} 的可用行情`);
  }
  if (deep && bars?.length) return { chart, from: bars[0].time, data: bars };
  if (bars?.length && bars[0].time < bounds.first) return { chart, from: bars[0].time };
}

export function openReplayCalendar(
  workspace: VelaWorkspace,
  trigger: HTMLButtonElement,
  selected: number | null,
  onSelect: (cell: string, time: number) => void,
  archiveLast?: number,
): Popover | undefined {
  const cell = workspace.active;
  const { symbol, timeframe, displayTimezone } = cell;
  const bounds = cell.chart.replay.bounds;
  if (!bounds) {
    workspace.toast('请等待图表行情加载后再选择日期', 'info');
    return;
  }
  const tf = normalizeTimeframe(timeframe);
  const step = timeframeToMs(tf);
  // Vela labels daily and longer bars by UTC date, even on a local-time intraday axis.
  const daily = step >= DAY;
  const zone = daily || displayTimezone === 'Etc/UTC' ? 'UTC' : displayTimezone;
  const clock = chartClock(zone);
  const last = archiveLast ?? bounds.last;
  const previous = daily ? bucketStartUtc(last - 1, tf, step) : last - step;
  const initial = clock.format(selected !== null && selected < last ? selected : previous);
  const form = document.createElement('form');
  form.innerHTML = `
    <div class="tv-replay-calendar-head"><strong>回放起点</strong><span></span></div>
    <div class="tv-replay-fields">
      <input type="text" aria-label="回放日期" placeholder="YYYY-MM-DD" autocomplete="off">
      <input type="time" aria-label="回放时间">
    </div>
    <div role="alert"></div>
    <button class="tv-btn-primary" type="submit">开始回放</button>
  `;
  form.querySelector('span')!.textContent = zone;
  const date = form.querySelector<HTMLInputElement>('[type=text]')!;
  const time = form.querySelector<HTMLInputElement>('[type=time]')!;
  const error = form.querySelector<HTMLElement>('[role=alert]')!;
  date.value = initial.slice(0, 10);
  time.hidden = daily;
  time.step = step < 60_000 ? '1' : '60';
  time.value = initial.slice(11, step < 60_000 ? 19 : 16);
  const picker = new DatePicker({
    value: date.value,
    today: new Date(clock.format(Date.now())),
    i18n: workspace.i18n,
    onPick(value) {
      date.value = value;
      picker.setValue(value);
      error.textContent = '';
    },
  });
  form.querySelector('.tv-replay-fields')!.before(picker.el);
  form.addEventListener('input', (event) => {
    error.textContent = '';
    if (event.target === date) {
      const value = normalizeDateInput(date.value);
      if (value) picker.setValue(value);
    }
  });
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    if (cell !== workspace.active || symbol !== cell.symbol || timeframe !== cell.timeframe || displayTimezone !== cell.displayTimezone) {
      popover.hide();
      workspace.toast('图表已切换，请重新选择回放日期', 'info');
      return;
    }
    const value = normalizeDateInput(date.value);
    const instant = value ? clock.parse(value, daily ? '00:00' : time.value) : null;
    const first = earliestReplayTime(cell);
    const current = cell.chart.replay.bounds;
    if (instant === null) {
      error.textContent = !value ? '请输入有效日期（YYYY-MM-DD）' : '请输入该时区内有效的时间';
    } else if (!current || first === undefined) {
      error.textContent = '请等待图表行情加载';
    } else if (instant < first) {
      error.textContent = `最早可选：${clock.format(first).slice(0, daily ? 10 : 19).replace('T', ' ')}`;
    } else if (instant >= (archiveLast ?? current.last)) {
      error.textContent = '请选择最新一根 K 线之前的时间';
    } else {
      onSelect(cell.id, daily ? bucketStartUtc(instant, tf, step) : instant);
    }
  });

  const resize = new ResizeObserver(() => popover.reposition());
  const popover = new Popover({
    trigger, content: form, className: 'tv-replay-calendar', side: 'top', align: 'center',
    onClose() {
      resize.disconnect();
      picker.destroy();
      trigger.setAttribute('aria-expanded', 'false');
    },
  });
  popover.el.setAttribute('role', 'dialog');
  popover.el.setAttribute('aria-label', '选择回放起点');
  trigger.setAttribute('aria-expanded', 'true');
  popover.show();
  resize.observe(form);
  return popover;
}
