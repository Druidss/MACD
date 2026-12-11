import { createTheme } from '@luxalgo/vela';
import type { VelaTheme } from '@luxalgo/vela';

/**
 * TradingView Supercharts Dark palette:
 * - Canvas:  #131722
 * - Chrome:  #1E222D
 * - Border:  #2A2E39
 * - Grid:    #1F2330
 * - Bullish: #089981
 * - Bearish: #F23645
 * - Accent:  #2962FF
 */
export const TV_DARK_BASE: VelaTheme = {
  background: '#131722',
  textColor: '#D1D4DC',
  gridColor: '#1F2330',
  borderColor: '#2A2E39',
  upColor: '#089981',
  downColor: '#F23645',
  fontFamily:
    "-apple-system, BlinkMacSystemFont, 'Trebuchet MS', Roboto, Ubuntu, 'PingFang SC', 'Microsoft YaHei', sans-serif",
};

export const TV_LIGHT_BASE: VelaTheme = {
  background: '#FFFFFF',
  textColor: '#131722',
  gridColor: '#F0F3FA',
  borderColor: '#E0E3EB',
  upColor: '#089981',
  downColor: '#F23645',
  fontFamily:
    "-apple-system, BlinkMacSystemFont, 'Trebuchet MS', Roboto, Ubuntu, 'PingFang SC', 'Microsoft YaHei', sans-serif",
};

export const tvDarkTheme = createTheme({
  base: TV_DARK_BASE,
  accent: '#2962FF',
  radius: 'sm',
});

export const tvLightTheme = createTheme({
  base: TV_LIGHT_BASE,
  accent: '#2962FF',
  radius: 'sm',
});
