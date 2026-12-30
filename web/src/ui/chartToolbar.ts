import { timeframeToMs } from '@luxalgo/vela';
import type { VelaWorkspace } from '@luxalgo/vela/workspace';
import { copyWorkspaceScreenshot } from './screenshotClipboard';
import { TIMEFRAMES, normalizeTimeframe, timeframeLabel } from '../providers/fullHistoryProvider';

export function mountChartToolbar(workspace: VelaWorkspace): void {
  const { root, keymap } = workspace;
  const chips = root.querySelector<HTMLElement>('.vela-widget-tf-chips');
  const caret = root.querySelector<HTMLElement>('.vela-widget-tf-caret');
  const symbol = root.querySelector<HTMLElement>('.vela-widget-symbol');
  const mobilePicker = root.querySelector<HTMLElement>('.vela-mb-tf');
  if (!chips || !caret || !symbol) throw new Error('Missing Vela timeframe or symbol control');

  chips.setAttribute('role', 'group');
  chips.setAttribute('aria-label', 'K 线周期');
  const showCurrent = () => {
    chips.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  };
  const syncOverlays = () => {
    for (const cell of workspace.cells()) {
      const label = timeframeLabel(cell.timeframe);
      if (!label.endsWith('d')) continue;
      cell.host.querySelectorAll('.vela-sl-meta, .vela-watermark > span:first-child').forEach((el) => {
        const text = el.textContent;
        if (text && /\d+[wM]$/.test(text)) el.textContent = text.replace(/\d+[wM]$/, label);
      });
    }
  };
  const syncToolbar = () => {
    const { active } = workspace;
    const icon = active.chart.data.symbolIcon(active.symbol);
    symbol.toggleAttribute('data-icon', !!icon);
    symbol.style.setProperty('--tv-symbol-icon', icon ? `url("${icon}")` : '');

    // Vela sorts favorites by duration and abbreviates 7D/30D/60D as calendar weeks/months.
    const unavailable = active.unavailableTimeframes();
    const current = normalizeTimeframe(active.timeframe);
    const favorites = [...new Set(workspace.getState().timeframeFavorites)]
      .filter((tf) => !unavailable.includes(tf))
      .sort((a, b) => timeframeToMs(a) - timeframeToMs(b));
    const seen = new Set<string>();
    chips.querySelectorAll('button').forEach((button, index) => {
      const selected = button.hasAttribute('aria-current');
      if (!selected && !favorites[index]) return;
      const tf = selected ? current : normalizeTimeframe(favorites[index]);
      button.style.display = !selected && (tf === current || seen.has(tf)) ? 'none' : '';
      seen.add(tf);
      const label = timeframeLabel(tf);
      button.style.order = String(TIMEFRAMES.indexOf(tf));
      if (button.textContent !== label) {
        button.textContent = label;
        if (!selected) button.setAttribute('aria-label', `将周期切换为 ${label}`);
      }
    });
    const menu = root.querySelector('[aria-labelledby="vela-topbar-tf"]');
    menu?.querySelectorAll<HTMLElement>('[data-value]').forEach((item) => {
      const label = item.querySelector('.vela-menu-label');
      if (label && item.dataset.value) label.textContent = timeframeLabel(item.dataset.value);
    });
    if (mobilePicker) mobilePicker.textContent = timeframeLabel(current);
    if (caret.dataset.solo && caret.firstChild instanceof Text) {
      caret.firstChild.data = timeframeLabel(current);
      caret.setAttribute('aria-label', `周期：${timeframeLabel(current)}`);
    }
    syncOverlays();
    showCurrent();
  };

  // The caret is rebuilt even when a symbol has no available favorite chips.
  new MutationObserver(syncToolbar).observe(caret, { childList: true });
  workspace.on('state:changed', syncOverlays);
  new ResizeObserver(showCurrent).observe(chips);
  mobilePicker?.addEventListener('click', () => {
    root.querySelectorAll('.vela-tfd-grid button').forEach((button, i) => {
      if (TIMEFRAMES[i]) button.textContent = timeframeLabel(TIMEFRAMES[i]);
    });
  });
  chips.addEventListener('wheel', (event) => {
    if (event.ctrlKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY) || chips.scrollWidth <= chips.clientWidth) return;
    event.preventDefault();
    chips.scrollLeft += event.deltaY;
  }, { passive: false });
  syncToolbar();

  root.querySelector('[id="vela-action-screenshot"], .vela-widget-screenshot')?.setAttribute('aria-keyshortcuts', 'Control+Shift+S');
  keymap.register({
    id: 'chart.quick-screenshot',
    label: '复制图表截图到剪贴板',
    category: '图表',
    keys: 'ctrl+shift+s',
    run: (event) => {
      if (!event.repeat) void copyWorkspaceScreenshot(workspace);
    },
  });
  // Vela listens inside the chart. Route this shortcut from the rest of the page too.
  document.addEventListener('keydown', (event) => {
    if (!event.defaultPrevented && event.ctrlKey && event.shiftKey && event.key.toLowerCase() === 's') {
      keymap.handleKeydown(event);
    }
  });
}
