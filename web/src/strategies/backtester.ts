import type { OHLCV } from '@luxalgo/vela';

export interface StrategyParams {
  emaEntry: number;
  emaExit: number;
  macdFast: number;
  macdSlow: number;
  macdSignal: number;
  delayBars: number;
  h4DifThreshold: number;
  stopLossOffset: number;
  pivotLookback: number;
  initialCapital: number;
  orderCash: number;
  commissionPct: number;
  startTimeMs?: number;
}

export interface TradeRecord {
  id: number;
  entryTime: number;
  entryPrice: number;
  exitTime: number;
  exitPrice: number;
  qtyRatio: number; // 0.5 for half exit, 1.0 for full exit
  reason: '止盈50%' | '止损' | '二次止损';
  pnlCash: number;
  pnlPct: number;
}

export interface BacktestResult {
  params: StrategyParams;
  trades: TradeRecord[];
  equityCurve: Array<{ time: number; equity: number }>;
  totalClosedTrades: number;
  winRatePct: number;
  netProfitCash: number;
  returnPct: number;
  profitFactor: number;
  maxDrawdownCash: number;
  maxDrawdownPct: number;
  avgTradePct: number;
  barsTested: number;
  startMs: number;
  endMs: number;
}

function calcEma(values: number[], length: number): number[] {
  const out = new Array<number>(values.length).fill(Number.NaN);
  if (values.length === 0 || length <= 0) return out;
  const k = 2 / (length + 1);
  let ema = values[0];
  out[0] = ema;
  for (let i = 1; i < values.length; i++) {
    ema = values[i] * k + ema * (1 - k);
    out[i] = ema;
  }
  return out;
}

function calcMacd(closes: number[], fast: number, slow: number, sig: number) {
  const emaFast = calcEma(closes, fast);
  const emaSlow = calcEma(closes, slow);
  const dif = closes.map((_, i) => emaFast[i] - emaSlow[i]);
  const dea = calcEma(dif, sig);
  const hist = dif.map((d, i) => d - dea[i]);
  return { dif, dea, hist };
}

/**
 * 1:1 deterministic mirror of MACD.pine (process_orders_on_close=false -> fill at next bar open).
 * Runs across all 80,000+ 1H bars in ~20ms in browser JS.
 */
export function runMacdEmaBacktest(
  bars1h: OHLCV[],
  bars4h: OHLCV[],
  params: StrategyParams
): BacktestResult {
  if (bars1h.length < 100) {
    return {
      params,
      trades: [],
      equityCurve: [],
      totalClosedTrades: 0,
      winRatePct: 0,
      netProfitCash: 0,
      returnPct: 0,
      profitFactor: 0,
      maxDrawdownCash: 0,
      maxDrawdownPct: 0,
      avgTradePct: 0,
      barsTested: bars1h.length,
      startMs: bars1h[0]?.time ?? 0,
      endMs: bars1h[bars1h.length - 1]?.time ?? 0,
    };
  }

  const closes1h = bars1h.map((b) => b.close);
  const emaEntryArr = calcEma(closes1h, params.emaEntry);
  const emaExitArr = calcEma(closes1h, params.emaExit);
  const macd1h = calcMacd(closes1h, params.macdFast, params.macdSlow, params.macdSignal);

  // Compute 4H DIF without lookahead: map each 1H bar to the latest CLOSED 4H bar
  const closes4h = bars4h.map((b) => b.close);
  const macd4h = calcMacd(closes4h, params.macdFast, params.macdSlow, params.macdSignal);
  const H4_MS = 4 * 3_600_000;

  let idx4h = -1;
  let inTradableSegment = false;
  let delayCounter = 0;
  let recentHigh: number | null = null;

  // Position state
  let posQty = 0; // BTC quantity
  let posEntryPrice = 0;
  let posEntryTime = 0;
  let halfClosed = false;

  // Pending next-bar-open order (process_orders_on_close = false)
  let pendingAction: null | 'entry' | 'tp50' | 'sl_full' | 'sl_second' = null;

  let equity = params.initialCapital;
  let peakEquity = equity;
  let maxDrawdownCash = 0;
  let maxDrawdownPct = 0;
  const trades: TradeRecord[] = [];
  const equityCurve: Array<{ time: number; equity: number }> = [];
  let tradeSeq = 0;

  const commRate = params.commissionPct / 100;
  const L = params.pivotLookback;
  const startFilter = params.startTimeMs ?? 0;

  for (let i = 1; i < bars1h.length; i++) {
    const bar = bars1h[i];

    // 1. Execute any pending order from previous bar at current bar open
    if (pendingAction && bar.time >= startFilter) {
      const fillPrice = bar.open;
      if (pendingAction === 'entry' && posQty === 0) {
        posQty = params.orderCash / fillPrice;
        posEntryPrice = fillPrice;
        posEntryTime = bar.time;
        halfClosed = false;
        recentHigh = null;
        equity -= params.orderCash * commRate;
      } else if (pendingAction === 'tp50' && posQty > 0 && !halfClosed) {
        const closeQty = posQty * 0.5;
        const gross = (fillPrice - posEntryPrice) * closeQty;
        const comm = closeQty * fillPrice * commRate;
        const net = gross - comm;
        equity += net;
        posQty -= closeQty;
        halfClosed = true;
        tradeSeq++;
        trades.push({
          id: tradeSeq,
          entryTime: posEntryTime,
          entryPrice: posEntryPrice,
          exitTime: bar.time,
          exitPrice: fillPrice,
          qtyRatio: 0.5,
          reason: '止盈50%',
          pnlCash: net,
          pnlPct: ((fillPrice - posEntryPrice) / posEntryPrice) * 100 - params.commissionPct * 2,
        });
      } else if ((pendingAction === 'sl_full' || pendingAction === 'sl_second') && posQty > 0) {
        const closeQty = posQty;
        const gross = (fillPrice - posEntryPrice) * closeQty;
        const comm = closeQty * fillPrice * commRate;
        const net = gross - comm;
        equity += net;
        tradeSeq++;
        trades.push({
          id: tradeSeq,
          entryTime: posEntryTime,
          entryPrice: posEntryPrice,
          exitTime: bar.time,
          exitPrice: fillPrice,
          qtyRatio: halfClosed ? 0.5 : 1.0,
          reason: pendingAction === 'sl_second' ? '二次止损' : '止损',
          pnlCash: net,
          pnlPct: ((fillPrice - posEntryPrice) / posEntryPrice) * 100 - params.commissionPct * 2,
        });
        posQty = 0;
        halfClosed = false;
      }
      pendingAction = null;

      if (equity > peakEquity) peakEquity = equity;
      const ddCash = peakEquity - equity;
      if (ddCash > maxDrawdownCash) maxDrawdownCash = ddCash;
      const ddDenom = Math.max(peakEquity, params.orderCash);
      const ddPct = (ddCash / ddDenom) * 100;
      if (ddPct > maxDrawdownPct) maxDrawdownPct = ddPct;
    }

    // Advance 4H index to latest 4H bar that has already closed at or before bar.time
    while (idx4h + 1 < bars4h.length && bars4h[idx4h + 1].time + H4_MS <= bar.time) {
      idx4h++;
    }
    const dif4h = idx4h >= 0 ? macd4h.dif[idx4h] : 0;

    // 2. Segment state machine (1H DEA crossing 0 with delay confirmation)
    const prevDea = macd1h.dea[i - 1];
    const currDea = macd1h.dea[i];
    const deaCrossAbove = prevDea <= 0 && currDea > 0;
    const deaCrossBelow = prevDea >= 0 && currDea < 0;

    if (deaCrossAbove) {
      inTradableSegment = true;
      delayCounter = 0;
    }
    if (deaCrossBelow) {
      delayCounter = 1;
      inTradableSegment = true;
    } else if (delayCounter > 0 && delayCounter < params.delayBars) {
      delayCounter++;
      inTradableSegment = true;
    } else if (delayCounter >= params.delayBars) {
      inTradableSegment = false;
    }

    // 3. Pivot high detection (ta.pivothigh(high, L, L) confirms at index i for candidate i - L)
    if (i >= 2 * L) {
      const candIdx = i - L;
      const candHigh = bars1h[candIdx].high;
      let isPivot = true;
      for (let j = candIdx - L; j <= i; j++) {
        if (j !== candIdx && bars1h[j].high >= candHigh) {
          isPivot = false;
          break;
        }
      }
      if (isPivot) {
        recentHigh = candHigh;
      }
    }

    // 4. Signal evaluation at close of bar i (skipped before date range filter)
    if (bar.time >= startFilter && i >= Math.max(params.emaExit, 60)) {
      const emaEntry = emaEntryArr[i];
      const prevEmaEntry = emaEntryArr[i - 1];
      const emaExit = emaExitArr[i];

      const h4Filter = dif4h <= params.h4DifThreshold;
      const emaFilter = emaEntry > emaExit;
      const crossOverEntry = bars1h[i - 1].close <= prevEmaEntry && bar.close > emaEntry;
      const longEntry = crossOverEntry && inTradableSegment && h4Filter && emaFilter;

      const stopLossLevel = emaExit - params.stopLossOffset;
      const secondStopLossLevel = emaExit + params.stopLossOffset;
      const longStopLoss = bar.close < stopLossLevel;
      const breakoutRecentHigh = recentHigh !== null && bar.close > recentHigh && !halfClosed;
      const longSecondStopLoss = halfClosed && bar.close < secondStopLossLevel;

      const inPos = posQty > 0;
      if (longEntry && !inPos) {
        pendingAction = 'entry';
      } else if (inPos && breakoutRecentHigh) {
        pendingAction = 'tp50';
      } else if (inPos && !halfClosed && longStopLoss) {
        pendingAction = 'sl_full';
      } else if (inPos && longSecondStopLoss) {
        pendingAction = 'sl_second';
      }

      // Downsampled equity curve points for crisp sparkline (~160 pts max)
      if (i % Math.max(1, Math.floor(bars1h.length / 180)) === 0 || i === bars1h.length - 1) {
        const unreal = posQty > 0 ? (bar.close - posEntryPrice) * posQty : 0;
        equityCurve.push({ time: bar.time, equity: equity + unreal });
      }
    }
  }

  let wins = 0;
  let grossWin = 0;
  let grossLoss = 0;
  let sumPct = 0;

  for (const t of trades) {
    if (t.pnlCash > 0) {
      wins++;
      grossWin += t.pnlCash;
    } else {
      grossLoss += Math.abs(t.pnlCash);
    }
    sumPct += t.pnlPct;
  }

  const netProfitCash = equity - params.initialCapital;
  const returnPct = (netProfitCash / params.initialCapital) * 100;
  const winRatePct = trades.length > 0 ? (wins / trades.length) * 100 : 0;
  const profitFactor = grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? 99.9 : 0;
  const avgTradePct = trades.length > 0 ? sumPct / trades.length : 0;

  const filteredBars = bars1h.filter((b) => b.time >= startFilter);

  return {
    params,
    trades,
    equityCurve,
    totalClosedTrades: trades.length,
    winRatePct,
    netProfitCash,
    returnPct,
    profitFactor,
    maxDrawdownCash,
    maxDrawdownPct,
    avgTradePct,
    barsTested: filteredBars.length,
    startMs: filteredBars[0]?.time ?? 0,
    endMs: filteredBars[filteredBars.length - 1]?.time ?? 0,
  };
}
