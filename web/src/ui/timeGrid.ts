import { cashDays, cashHours } from '../providers/spxComposite.ts';
import { NativeRenderer, registerRendererLayer, type CrosshairEvent, type VelaTheme } from '@luxalgo/vela';
import { chartClock, DAY } from './chartClock.ts';
import { VERTICAL_MIRROR_LAYER, mirroredLines } from './verticalMirror.ts';

// The reference 1h chart spans 22 day divisions in 981 px.
const GRID_WIDTH = 981 / 22;
const INITIAL_PITCH = GRID_WIDTH / 24;
const LAYER = 'tv-time-grid';

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function sameReadout(prev: CrosshairEvent, next: CrosshairEvent): boolean {
  if (prev.time !== next.time || prev.price !== next.price ||
      prev.paneId !== next.paneId || prev.paneKind !== next.paneKind) return false;
  const a = prev.ohlc;
  const b = next.ohlc;
  if (!a || !b || a.time !== b.time || a.open !== b.open || a.high !== b.high ||
      a.low !== b.low || a.close !== b.close || a.volume !== b.volume) return false;
  if (prev.values.size !== next.values.size) return false;
  for (const [id, value] of next.values) {
    if (prev.values.get(id) !== value) return false;
  }
  return true;
}

export class TvRenderer extends NativeRenderer {
  isSpx=()=>false;
  private timeGridVisible = true;
  private capturing = false;
  private mirroredPort: NativeRenderer['userDrawingsPort'];
  private mirrorSignature = '';

  // This port is the authoritative document stream used by Vela itself. Mirroring
  // through a renderer layer, rather than adding fake drawings, preserves undo/redo,
  // drawing IDs, labels, edits and deletion across the synchronized five charts.
  override get userDrawingsPort(): NativeRenderer['userDrawingsPort'] {
    const port=super.userDrawingsPort;
    if(port && this.mirroredPort!==port) {
      this.mirroredPort=port;
      this.mirrorSignature='';
      const sync=port.syncDrawings.bind(port);
      port.syncDrawings=(docs)=>{
        sync(docs);
        const lines=mirroredLines(docs), signature=JSON.stringify(lines);
        if(signature===this.mirrorSignature)return;
        this.mirrorSignature=signature;
        this.setNativeData(VERTICAL_MIRROR_LAYER,lines);
      };
    }
    return port;
  }

  override mount(container: HTMLElement, theme: VelaTheme): void {
    this.isSpx=()=>!!container.closest('[data-spx-session]');
    super.mount(container, theme);
    super.applyConfig({ grid: { vertLines: { visible: false } } });
    this.setNativeData(LAYER, this);
  }

  override onCrosshairMove(callback: (event: CrosshairEvent) => void) {
    // A horizontal drag moves the canvas under the same candle. Skip identical DOM
    // readouts, not pointer events: Vela has already positioned the crosshair.
    let previous: CrosshairEvent | undefined;
    return super.onCrosshairMove((event) => {
      if (previous && sameReadout(previous, event)) return;
      previous = event;
      callback(event);
    });
  }

  // Every row of the vertical grid is identical. Stretch one native-width row on screen;
  // Vela's PNG compositor copies raw bitmaps 1:1, so paint all rows for that frame.
  sizeTimeGrid(canvas: HTMLCanvasElement, height: number, dpr: number): void {
    const rows = this.capturing ? height : 1;
    if (canvas.height === rows) return;
    canvas.height = rows;
    canvas.style.height = `${height / dpr}px`;
  }

  override screenshotCanvas(): HTMLCanvasElement | null {
    this.capturing = true;
    try {
      return super.screenshotCanvas();
    } finally {
      this.capturing = false;
    }
  }

  // Keep the user's setting in the dialog and saved workspace, but paint verticals only once.
  override getConfig() {
    const config = super.getConfig();
    config.grid.vertLines.visible = this.timeGridVisible;
    return config;
  }

  override applyConfig(patch: unknown): void {
    const config = isRecord(patch) ? patch : {};
    const grid = isRecord(config.grid) ? config.grid : {};
    const vertLines = isRecord(grid.vertLines) ? grid.vertLines : {};
    if (typeof vertLines.visible === 'boolean') this.timeGridVisible = vertLines.visible;
    super.applyConfig({ ...config, grid: { ...grid, vertLines: { ...vertLines, visible: false } } });
  }
}

registerRendererLayer({
  id: LAYER,
  placement: 'below-data',
  create() {
    let ctx: CanvasRenderingContext2D;
    let fitted = false;
    let zone = '';
    let clock: ReturnType<typeof chartClock>;

    return {
      mount(canvas) {
        const context = canvas.getContext('2d');
        if (!context) throw new Error('Cannot initialize the chart time grid');
        ctx = context;
      },
      render({ data, coords }) {
        const { canvas } = ctx;
        ctx.clearRect(0, 0, canvas.width, canvas.height);
        if (!(data instanceof TvRenderer) || !coords.width || !coords.barInterval) return;
        data.sizeTimeGrid(canvas, coords.toBitmap(coords.height), coords.dpr);

        // Only seed the initial zoom. Vela keeps the user's zoom through reloads and replay.
        if (!fitted) {
          fitted = true;
          const right = coords.rightEdgeLogical;
          data.setVisibleRange({
            from: coords.logicalToTime(Math.max(0, right - coords.width / INITIAL_PITCH)),
            to: coords.logicalToTime(right),
          });
        }

        const { grid, timeScale } = data.getConfig();

        const { from, to } = coords.visibleTimeRange();
        // Shade cash hours only on intraday frames below 4h; at 4h and above a bar spans the session.
        if(data.isSpx() && coords.barInterval<4*3600000){
          ctx.fillStyle='rgba(190, 156, 255, 0.145)';
          const half=coords.pxPerBar()/2;
          for(let d=Math.floor(from/DAY)*DAY;d<=to;d+=DAY){
            if(!cashDays.has(d))continue;
            const {start,end}=cashHours(d);
            if(end<from || start>to)continue;
            const x=coords.timeToX(start)-half;
            const right=coords.timeToX(end)-half;
            if(right>x)ctx.fillRect(x*coords.dpr,0,(right-x)*coords.dpr,canvas.height);
          }
        }
        if (!grid.vertLines.visible || !data.readFeature('gridlines')) return;
        const bars = Math.max(1, Math.round(GRID_WIDTH / coords.pxPerBar()));
        const step = bars * coords.barInterval;
        let offset = 0;
        if (coords.barInterval < DAY) {
          if (zone !== timeScale.timezone) {
            zone = timeScale.timezone;
            clock = chartClock(zone);
          }
          offset = clock.offset((from + to) / 2);
        }
        const start = Math.max(from, coords.logicalToTime(0));
        const first = Math.ceil((start + offset) / step) * step - offset;
        const width = coords.toBitmap(1);
        ctx.fillStyle = grid.vertLines.color;
        for (let time = first; time <= to; time += step) {
          if (coords.isInCompressedGap(time)) continue;
          const x = coords.toBitmap(coords.timeToX(time));
          ctx.fillRect(x, 0, width, canvas.height);
        }
      },
    };
  },
});
