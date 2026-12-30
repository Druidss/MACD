import type { Vela } from '@luxalgo/vela';
import { registerStatePersistence, type WidgetContext } from '@luxalgo/vela/plugin';
import type { VelaWorkspace } from '@luxalgo/vela/workspace';

// Vela's state document keeps indicators but not pane heights, and a separator drag
// schedules no save. Keep the heights in each chart's `ext` so they persist locally in
// real time and travel with cloud-saved layouts.
import { FIVE_LAYOUT, PANE_HEIGHTS_KEY as KEY } from './fiveGeometry.ts';
// Five-panel views open with candles : MACD at 6 : 4 instead of Vela's 3 : 1.
const FIVE_WEIGHTS = { price: 6, study: 4 };
const VELA_WEIGHTS = { price: 3, study: 1 };

interface Pane {
  id: string;
  kind: string;
  heightWeight?: number;
  indicators: Array<{ title: string }>;
}
interface SavedPane { key: string; study: number; weight: number }

// A pane is named by what it shows; a study pane also keeps its position so a renamed
// indicator (new MACD inputs) still finds its height.
function describe(chart: Vela) {
  let study = -1;
  return (chart.panes.list() as Pane[]).map(pane => ({
    pane,
    key: pane.kind === 'price' ? 'price' : `study:${pane.indicators.map(i => i.title).sort().join('|')}`,
    study: pane.kind === 'price' ? -1 : ++study,
  }));
}

function isSaved(value: unknown): value is SavedPane[] {
  return Array.isArray(value) && value.every(p =>
    p && typeof p.key === 'string' && Number.isInteger(p.study) && typeof p.weight === 'number' && p.weight > 0 && Number.isFinite(p.weight));
}

const pending = new WeakMap<Vela, SavedPane[]>();
const applied = new WeakMap<Vela, Set<string>>();
let shell: WidgetContext | undefined;
let applying = false;
const fiveInitialized = new WeakSet<Vela>();

function setWeight(chart: Vela, paneId: string, weight: number) {
  applying = true;
  try {
    chart.panes.setHeightWeight(paneId, weight);
  } finally {
    applying = false;
  }
}

// Apply a restored document's heights once per pane, as the panes appear.
function restoreSaved(chart: Vela) {
  const saved = pending.get(chart);
  if (!saved) return;
  const done = applied.get(chart) ?? new Set<string>();
  applied.set(chart, done);
  for (const { pane, key, study } of describe(chart)) {
    if (done.has(key) || pane.heightWeight === undefined) continue;
    const match = saved.find(s => s.key === key) ?? (study >= 0 ? saved.find(s => s.study === study && s.key !== 'price') : undefined);
    done.add(key);
    if (match && Math.abs(pane.heightWeight - match.weight) > 1e-6) setWeight(chart, pane.id, match.weight);
  }
}

// Untouched panes (still Vela's 3 : 1) of a five-panel view take the 6 : 4 default.
function fiveDefault(workspace: VelaWorkspace, chart: Vela) {
  if (workspace.layout.id !== FIVE_LAYOUT || fiveInitialized.has(chart)) return;
  if (pending.has(chart)) { fiveInitialized.add(chart); return; }
  const panes = describe(chart);
  const price = panes.find(p => p.study < 0)?.pane;
  const studies = panes.filter(p => p.study >= 0).map(p => p.pane);
  if (!price || !studies.length || price.heightWeight === undefined || studies.some(p => p.heightWeight === undefined)) return;
  fiveInitialized.add(chart);
  if (price.heightWeight !== VELA_WEIGHTS.price || studies.some(p => p.heightWeight !== VELA_WEIGHTS.study)) return;
  setWeight(chart, price.id, FIVE_WEIGHTS.price);
  for (const pane of studies) setWeight(chart, pane.id, FIVE_WEIGHTS.study);
}

registerStatePersistence({
  key: KEY,
  scope: 'cell',
  serialize({ chart }) {
    const panes = describe(chart);
    // Before the panes are laid out, keep what the document carried.
    if (!panes.length || panes.some(p => p.pane.heightWeight === undefined)) return pending.get(chart);
    return panes.map(({ pane, key, study }) => ({ key, study, weight: pane.heightWeight! }));
  },
  restore(payload, { chart }) {
    if (!isSaved(payload)) return;
    pending.set(chart, payload);
    applied.set(chart, new Set());
    restoreSaved(chart);
  },
});

// Only a WidgetContext can schedule a save; capture it from the shell's first snapshot.
registerStatePersistence({
  key: 'macd.paneHeightsShell',
  scope: 'global',
  serialize(ctx) {
    shell = ctx;
    return undefined;
  },
  restore() {},
});

export function mountPaneHeights(workspace: VelaWorkspace): void {
  const watch = (chart: Vela) => {
    const sync = () => {
      if (applying) return;
      restoreSaved(chart);
      fiveDefault(workspace, chart);
      shell?.stateChanged();
    };
    chart.on('pane:changed', sync);
    chart.on('load:end', sync);
    sync();
  };
  workspace.getState();
  workspace.cells().forEach(cell => watch(cell.chart));
  workspace.on('cell:created', ({ id }) => {
    const cell = workspace.cell(id);
    if (cell) watch(cell.chart);
  });
  workspace.on('layout:changed', () => {
    for (const cell of workspace.cells()) fiveDefault(workspace, cell.chart);
    shell?.stateChanged();
  });
}
