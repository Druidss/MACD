import { registerWidgetAction } from '@luxalgo/vela/plugin';
import { iconEl, type Popover } from '@luxalgo/vela/ui';
import type { ChartCell, VelaWorkspace } from '@luxalgo/vela/workspace';
import { timeframeLabel } from '../providers/fullHistoryProvider';
import { earlierReplayClose, earliestReplayTime, openReplayCalendar, randomReplayTime, replayClose, replayContext, replayCut } from './replayCalendar';

function needsSeek(cell: ChartCell, cut: number) {
  const { cursorTime, nextTime } = cell.chart.replay.state;
  return cursorTime === null || cursorTime > cut || (nextTime !== null && nextTime <= cut);
}

export function mountChartReplay(workspace: VelaWorkspace, practice: boolean, onExit: () => void): void {
  const { replay } = workspace;
  const strip = document.createElement('div');
  strip.className = 'tv-replay';
  strip.setAttribute('role', 'group');
  strip.setAttribute('aria-label', 'K 线回放');
  strip.innerHTML = `
    <button class="tv-btn-secondary" data-preset>${practice ? '常规工作台' : '五图独立'}</button>
    <select class="tv-btn-secondary" data-mode aria-label="回放模式" title="切换模式会结束当前回放">
      <option value="shared">同步回放</option>
      <option value="independent">独立回放</option>
    </select>
    <select class="tv-btn-secondary" data-cell aria-label="当前回放图"></select>
    <span class="tv-replay-hint" role="status"></span>
    <button class="tv-btn-secondary" data-pick>点图选点</button>
    <button class="tv-btn-secondary" data-calendar aria-haspopup="dialog" aria-expanded="false">日历选点</button>
    <button class="tv-btn-secondary" data-random>随机 K 线</button>
    <button class="tv-btn-secondary" data-random-all title="每张图各自随机一个历史起点">各图随机</button>
    <div class="tv-replay-controls" hidden>
      <button class="tv-btn-primary" data-play>播放</button>
      <button class="tv-btn-secondary" data-step>下一根</button>
      <select class="tv-btn-secondary" data-speed aria-label="回放速度" title="1× 每秒一根">
        <option value="0.5">0.5×</option>
        <option value="1" selected>1×</option>
        <option value="2">2×</option>
        <option value="4">4×</option>
        <option value="8">8×</option>
      </select>
      <span class="tv-replay-count"></span>
      <button class="tv-btn-secondary" data-stop>结束本图</button>
    </div>
    <button class="tv-btn-secondary" data-exit>退出回放</button>
  `;
  const mode = strip.querySelector<HTMLSelectElement>('[data-mode]')!;
  const cellMenu = strip.querySelector<HTMLSelectElement>('[data-cell]')!;
  const hint = strip.querySelector<HTMLElement>('.tv-replay-hint')!;
  const pickButton = strip.querySelector<HTMLButtonElement>('[data-pick]')!;
  const calendarButton = strip.querySelector<HTMLButtonElement>('[data-calendar]')!;
  calendarButton.prepend(iconEl('calendar'));
  const randomAll = strip.querySelector<HTMLButtonElement>('[data-random-all]')!;
  const controls = strip.querySelector<HTMLElement>('.tv-replay-controls')!;
  const count = strip.querySelector<HTMLElement>('.tv-replay-count')!;
  const play = strip.querySelector<HTMLButtonElement>('[data-play]')!;
  const stop = strip.querySelector<HTMLButtonElement>('[data-stop]')!;
  const speed = strip.querySelector<HTMLSelectElement>('[data-speed]')!;
  const speeds = new Map<string, string>();
  const revealed = new Map<string, number>();
  const localWindows = new Map<ChartCell, { timeframe: string; last: number }>();
  const interval = () => 1000 / Number(speed.value);
  const clock = () => independent ? workspace.active.chart.replay : replay;
  const clockKey = () => independent ? workspace.active.id : '*';
  const scope = (cell: ChartCell) => independent ? [cell] : workspace.cells();
  let earlyTimer: number | undefined;
  const isPlaying = () => earlyTimer !== undefined || clock().state.playing;
  let undock: (() => void) | undefined;
  let calendar: Popover | undefined;
  let independent = practice;
  let loading = false;
  let generation = 0;
  const pickListeners: Array<() => void> = [];

  function report(error: unknown) {
    workspace.toast(`回放失败：${error instanceof Error ? error.message : String(error)}`, 'error');
  }

  function sync() {
    if (!undock) return;
    const cells = workspace.cells();
    const { active, remaining } = clock().state;
    const playing = isPlaying();
    const picking = pickListeners.length > 0;
    mode.hidden = cellMenu.hidden = cells.length < 2;
    mode.value = independent ? 'independent' : 'shared';
    cellMenu.options.length = cells.length;
    cells.forEach((cell, i) => {
      const state = cell.chart.replay.state;
      const label = `${i + 1} · ${cell.symbol.split(':').pop()} ${timeframeLabel(cell.timeframe)}`;
      const text = label + (state.active ? (independent ? state.playing : playing) ? ' ▶' : ' Ⅱ' : '');
      const option = cellMenu.options[i];
      if (option.value !== cell.id) option.value = cell.id;
      if (option.text !== text) option.text = text;
    });
    cellMenu.value = workspace.active.id;
    hint.hidden = !loading && !picking;
    hint.textContent = loading ? '正在载入回放…' : '点击历史 K 线选择起点';
    pickButton.hidden = picking || loading;
    pickButton.textContent = active ? '重选起点' : '点图选点';
    randomAll.hidden = !independent || cells.length < 2;
    controls.hidden = loading || !active || picking;
    stop.hidden = !independent;
    speed.value = speeds.get(clockKey()) ?? '1';
    play.textContent = playing ? '暂停' : '播放';
    count.textContent = `剩余 ${remaining} 根`;
    for (const el of strip.querySelectorAll<HTMLButtonElement | HTMLSelectElement>('button:not([data-exit]), select')) {
      el.disabled = loading;
    }
  }

  function clearPicker() {
    calendar?.destroy();
    calendar = undefined;
    for (const off of pickListeners.splice(0)) off();
  }

  function clearEarlyTimer() {
    window.clearTimeout(earlyTimer);
    earlyTimer = undefined;
  }

  function pause() {
    clearEarlyTimer();
    clock().pause();
    sync();
  }

  function revealThrough(close: number) {
    for (const cell of workspace.cells()) {
      const { chart } = cell;
      const { nextTime } = chart.replay.state;
      if (nextTime !== null && replayClose(cell, nextTime, chart.market.timeframe) <= close) {
        chart.replay.step();
      }
    }
  }

  function step() {
    const close = independent ? undefined : earlierReplayClose(workspace.cells());
    if (close === undefined) clock().step();
    else revealThrough(close);
  }

  function syncPlayback() {
    // Let Vela pace regular bars, but give a shortened session its own beat.
    if (replay.state.playing && earlierReplayClose(workspace.cells()) !== undefined) {
      earlyTimer = window.setTimeout(() => {
        earlyTimer = undefined;
        step();
        if (replay.state.active) replay.play(interval());
      }, interval());
      replay.pause();
    }
    sync();
  }

  async function restoreWindow(cell: ChartCell) {
    if (!localWindows.delete(cell) || workspace.cell(cell.id) !== cell || !cell.chart.market.offline) return;
    await cell.chart.setMarket({ symbol: cell.symbol, force: true });
  }

  async function reset(cells: readonly ChartCell[]) {
    if (independent) cells.forEach(c => c.chart.replay.stop());
    else replay.stop();
    await Promise.all(cells.map(restoreWindow));
  }

  function exit() {
    generation++;
    clearPicker();
    loading = false;
    undock?.();
    undock = undefined;
    void reset(workspace.cells()).catch(report).finally(onExit);
    revealed.clear();
    document.removeEventListener('keydown', cancelPick);
  }

  function cancelPick(event: KeyboardEvent) {
    if (event.key !== 'Escape' || calendar?.open) return;
    if (independent && pickListeners.length) {
      clearPicker();
      sync();
    } else if (controls.hidden) exit();
  }

  async function start(cell: ChartCell, time: number | null | 'random', all = false) {
    if (loading || !undock) return;
    if (time === null) return report('请选择最新一根之前的历史 K 线');
    const targets = all ? workspace.cells() : scope(cell);
    const markets = targets.map(c => ({ cell: c, symbol: c.symbol, tf: c.timeframe }));
    const session = ++generation;
    const current = () => {
      if (session !== generation) return false;
      if (markets.some(m => workspace.cell(m.cell.id) !== m.cell || m.symbol !== m.cell.symbol || m.tf !== m.cell.timeframe)) {
        throw new Error('图表已切换，请重新选择起点');
      }
      return true;
    };
    clearPicker();
    loading = true;
    sync();
    try {
      await reset(targets);
      if (!current()) return;
      const starts = new Map<ChartCell, number>();
      await Promise.all((all ? targets : [cell]).map(async target => {
        const from = time === 'random' ? await randomReplayTime(target, scope(target)) : time;
        const bounds = target.chart.replay.bounds;
        if (!bounds || from >= bounds.last) throw new Error('请选择最新一根之前的历史 K 线');
        starts.set(target, from);
      }));
      if (!current()) return;
      const reference = starts.get(cell)!;
      const context = await Promise.all(targets.map(c =>
        replayContext(c, starts.get(c) ?? replayCut(c, replayClose(cell, reference)))));
      if (!current()) return;
      await Promise.all(context.map(async (entry, i) => {
        if (!entry) return;
        if (entry.data) {
          const c = targets[i];
          const bounds = c.chart.replay.bounds;
          if (!bounds) throw new Error('图表历史范围已变化，请重新选点');
          localWindows.set(c, { timeframe: c.timeframe, last: bounds.last });
          await entry.chart.setMarket({ data: entry.data });
        } else {
          await entry.chart.replay.start({ from: entry.from });
        }
      }));
      if (!current()) return;
      if (independent) {
        await Promise.all(targets.map(c => c.chart.replay.start({ from: starts.get(c)! })));
      } else {
        await replay.start({ cell: cell.id, from: reference });
      }
      if (!current()) return;
      const ref = cell.chart.replay.state.cursorTime;
      if (ref === null) throw new Error('所选位置没有可回放的 K 线');
      const close = replayClose(cell, ref);
      for (const c of targets) {
        let cursor = c.chart.replay.state.cursorTime;
        const from = starts.get(c);
        const cut = replayCut(c, close);
        if (!independent && needsSeek(c, cut)) {
          await c.chart.replay.start({ from: cut });
          if (!current()) return;
          cursor = c.chart.replay.state.cursorTime;
        }
        if (cursor === null || (!independent && needsSeek(c, cut))) {
          throw new Error('其他图表不覆盖这个时段，请使用独立回放');
        }
        if (from !== undefined && (cursor > from || from >= replayClose(c, cursor) || (time === 'random' && from !== cursor))) {
          throw new Error('所选时段没有 K 线，请选择其他交易时段');
        }
      }
    } catch (error) {
      if (session === generation) {
        await reset(targets).catch(report);
        report(error);
      }
    } finally {
      if (session === generation) {
        loading = false;
        sync();
      }
    }
  }

  async function pick() {
    const cell = workspace.active;
    const session = ++generation;
    clearPicker();
    await reset(scope(cell));
    if (session !== generation || (independent && cell !== workspace.active)) return;
    for (const target of scope(cell)) {
      const { id, chart } = target;
      const { renderer } = chart;
      const crosshairOverride = renderer.get('crosshairOverride');
      const drawingsInteractive = renderer.get('drawingsInteractive');
      renderer.set({
        crosshairOverride: { horizontal: false, vertical: true, color: '#2962ff', width: 2,
          shadeRight: { color: 'rgba(19, 23, 34, 0.6)' } },
        drawingsInteractive: false,
      });
      const off = renderer.onClick(({ time }) => void start(target, time));
      pickListeners.push(() => {
        off();
        if (workspace.cell(id)?.chart === chart) renderer.set({ crosshairOverride, drawingsInteractive });
      });
    }
    sync();
  }

  function watch(cell: ChartCell) {
    const { chart, id } = cell;
    let carryCut: number | undefined;
    const update = () => {
      const cursor = chart.replay.state.cursorTime;
      if (cursor !== null) revealed.set(id, replayClose(cell, cursor, chart.market.timeframe));
      if (independent && !loading) sync();
    };
    chart.on('replay:start', () => {
      // On a timeframe switch the chart seeks before the cell publishes its new timeframe.
      const cut = carryCut;
      carryCut = undefined;
      if (!loading && cut !== undefined && needsSeek(cell, cut)) {
        void chart.replay.start({ from: cut }).catch(report);
      } else update();
    });
    chart.on('replay:step', update);
    chart.on('replay:pause', update);
    chart.on('replay:play', update);
    chart.on('replay:end', ({ reason }) => {
      carryCut = undefined;
      revealed.delete(id);
      if (reason === 'market') localWindows.delete(cell);
      if (independent && reason === 'finished') {
        void restoreWindow(cell).catch(report);
        workspace.toast(`${cell.symbol} ${timeframeLabel(cell.timeframe)} 回放结束`, 'info');
      }
      if (independent && !loading) sync();
    });
    chart.on('load:end', ({ timeframe, bars }) => {
      if (!undock || loading || !bars) return;
      const until = independent || !revealed.size ? revealed.get(id) : Math.max(...revealed.values());
      const cut = until === undefined ? undefined : replayCut(cell, until, timeframe);
      const first = earliestReplayTime(cell, timeframe);
      const windowTf = localWindows.get(cell)?.timeframe;
      if ((windowTf && windowTf !== timeframe) ||
          (cut !== undefined && first !== undefined && cut < first)) {
        void reset(scope(cell)).catch(report);
        workspace.toast('已切换到其他历史范围，请重新选择回放起点', 'info');
      } else if (chart.replay.state.cursorTime === null) carryCut = cut;
      sync();
    });
  }
  workspace.cells().forEach(watch);
  workspace.on('cell:created', ({ id }) => {
    const cell = workspace.cell(id);
    if (cell) watch(cell);
  });
  workspace.on('cell:destroyed', ({ id }) => {
    revealed.delete(id);
    speeds.delete(id);
    for (const cell of localWindows.keys()) if (cell.id === id) localWindows.delete(cell);
  });

  strip.querySelector('[data-preset]')!.addEventListener('click', () => {
    const url = new URL(location.href);
    url.search = '';
    if (!practice) {
      const cell = workspace.active;
      url.searchParams.set('replay', '5');
      const ticker = cell.chart.data.resolve(cell.symbol)?.ticker;
      if (ticker) url.searchParams.set('market', ticker);
    }
    location.assign(url);
  });
  cellMenu.addEventListener('change', () => workspace.setActiveCell(cellMenu.value));
  mode.addEventListener('change', () => {
    const next = mode.value === 'independent';
    clearPicker();
    void reset(workspace.cells()).catch(report);
    independent = next;
    if (independent) {
      for (const link of ['timeframe', 'symbol', 'viewport'] as const) workspace.sync.set(link, false);
    }
    sync();
  });
  calendarButton.addEventListener('click', () => {
    if (calendar?.open) return calendar.hide();
    const cell = workspace.active;
    const cursor = cell.chart.replay.state.cursorTime;
    pause();
    calendar = openReplayCalendar(workspace, calendarButton, cursor, (_, time) => void start(cell, time), localWindows.get(cell)?.last);
  });
  strip.querySelector('[data-random]')!.addEventListener('click', () => void start(workspace.active, 'random'));
  randomAll.addEventListener('click', () => void start(workspace.active, 'random', true));
  pickButton.addEventListener('click', () => void pick().catch(report));
  stop.addEventListener('click', () => {
    clearPicker();
    void reset([workspace.active]).catch(report);
  });
  strip.querySelector('[data-exit]')!.addEventListener('click', exit);
  play.addEventListener('click', () => {
    if (isPlaying()) pause();
    else clock().play(interval());
  });
  speed.addEventListener('change', () => {
    speeds.set(clockKey(), speed.value);
    if (isPlaying()) {
      clearEarlyTimer();
      clock().play(interval());
    }
  });
  strip.querySelector('[data-step]')!.addEventListener('click', () => {
    pause();
    step();
  });
  replay.on('replay:start', sync);
  replay.on('replay:step', () => {
    revealThrough(Math.max(...revealed.values()));
    syncPlayback();
  });
  replay.on('replay:pause', sync);
  replay.on('replay:play', syncPlayback);
  replay.on('replay:end', ({ reason }) => {
    clearEarlyTimer();
    if (reason === 'finished') {
      exit();
      workspace.toast('回放结束，已返回最新行情', 'info');
    } else sync();
  });
  workspace.on('cell:active', () => {
    if (independent) clearPicker();
    else calendar?.hide();
    sync();
  });
  workspace.on('state:changed', sync);
  workspace.on('layout:changed', () => {
    if (loading) return exit();
    clearPicker();
    sync();
  });
  function open() {
    undock = workspace.context().dockStrip(strip);
    document.addEventListener('keydown', cancelPick);
    if (independent) sync();
    else void pick().catch(report);
  }
  registerWidgetAction({
    id: 'chart.replay', target: 'topbar', align: 'left', mobile: 'menu',
    label: '回放', icon: 'replay',
    run: () => undock ? exit() : open(),
  });
  workspace.refreshActions();
  if (practice) open();
}
