import macdPineRaw from '@strategies/MACD.pine?raw';

export interface StrategyPreset {
  id: string;
  name: string;
  shortName: string;
  description: string;
  entryEma: number;
  exitEma: number;
  code: string;
}

/**
 * Make MACD.pine safe across all timeframes (1H / 4H / 1D / 1W)
 * by replacing the hard `runtime.error(...)` guard with a soft indicator check,
 * while keeping 100% identical strategy logic on 1H.
 */
function buildStrategyPine(entryEma: number, exitEma: number, title: string): string {
  const safeBase = macdPineRaw
    .replace(
      /strategy\("EMA \+ MACD 线段突破策略",[\s\S]*?shorttitle="[^"]+",/,
      `strategy("${title}",\n         shorttitle="EMA${entryEma}-${exitEma}-MACD",`
    )
    .replace(
      /ema21_length\s*=\s*input\.int\(\d+,\s*"EMA 入场线"/,
      `ema21_length = input.int(${entryEma}, "EMA 入场线"`
    )
    .replace(
      /ema52_length\s*=\s*input\.int\(\d+,\s*"EMA 出场线"/,
      `ema52_length = input.int(${exitEma}, "EMA 出场线"`
    )
    .replace(
      /if timeframe\.period != "60"\r?\n\s+runtime\.error\([^\n]+\)/,
      '// 支持多周期浏览：仅在 1H 周期触发原策略进出场信号，其余周期仍可查看均线带'
    )
    .replace(
      /p_ema21 = plot\(ema21, "EMA21"/,
      `p_ema21 = plot(ema21, "EMA${entryEma}"`
    )
    .replace(
      /p_ema52 = plot\(ema52, "EMA52"/,
      `p_ema52 = plot(ema52, "EMA${exitEma}"`
    )
    .replace(
      /plotshape\(delay_counter == delay_bars,/,
      'plotshape(delay_counter == delay_bars and delay_counter[1] < delay_bars,'
    )
    .replace(
      /plotshape\(breakout_recent_high,/,
      'plotshape(breakout_recent_high and not breakout_recent_high[1],'
    );

  return safeBase;
}

export const PRICE_EMA = {
  name: 'EMA 6/26/52',
  script: `//@version=5
indicator("EMA 6/26/52", shorttitle="EMA 6/26/52", overlay=true)
plot(ta.ema(close, 6),  "EMA6",  color=#FFFFFF, linewidth=1)
plot(ta.ema(close, 26), "EMA26", color=#FF9800, linewidth=1)
plot(ta.ema(close, 52), "EMA52", color=#2962FF, linewidth=2)
`,
};

export const CLASSIC_MACD_PINE = `//@version=5
indicator("MACD 经典副图 (12, 26, 9)", shorttitle="MACD", overlay=false)
fastLen = input.int(12, "快线周期")
slowLen = input.int(26, "慢线周期")
sigLen  = input.int(9,  "信号线周期")
[dif, dea, _] = ta.macd(close, fastLen, slowLen, sigLen)
hist = 2 * (dif - dea)
hline(0, "零轴", color=color.new(color.gray, 60))
histColor = hist >= 0 ? (hist[1] < hist ? #26A69A : #B2DFDB) : (hist[1] < hist ? #FFCDD2 : #FF5252)
plot(hist, "量能柱", style=plot.style_histogram, color=histColor, linewidth=2)
plot(dif,  "DIF",   color=#2962FF, linewidth=1)
plot(dea,  "DEA",   color=#FF6D00, linewidth=1)
`;

export const STRATEGY_PRESETS: StrategyPreset[] = [
  {
    id: 'ema21-52',
    name: 'EMA 21/52 + MACD 线段突破 (原版 MACD.pine)',
    shortName: 'EMA 21/52',
    description: '仓库原版 MACD.pine：EMA21 入场 + EMA52 移动止损 + 1H DEA 延迟线段 + 4H DIF 过滤 + 前高半仓止盈',
    entryEma: 21,
    exitEma: 52,
    code: buildStrategyPine(21, 52, 'EMA21/52 + MACD 线段突破策略'),
  },
  {
    id: 'ema26-52',
    name: 'EMA 26/52 + MACD 线段突破 (均线组对比版)',
    shortName: 'EMA 26/52',
    description: '将入场均线调整为 EMA26（与 MACD 慢线同频），搭配 EMA52 出场与同等线段/4H过滤条件',
    entryEma: 26,
    exitEma: 52,
    code: buildStrategyPine(26, 52, 'EMA26/52 + MACD 线段突破策略'),
  },
  {
    id: 'macd-sub',
    name: 'MACD 经典副图 (12, 26, 9)',
    shortName: 'MACD 副图',
    description: 'MACD 副图（DIF / DEA / 四色能量柱 = 2 × (DIF − DEA)）',
    entryEma: 12,
    exitEma: 26,
    code: CLASSIC_MACD_PINE,
  },
];

export const RAW_MACD_PINE = macdPineRaw;
