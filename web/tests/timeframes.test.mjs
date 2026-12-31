import assert from 'node:assert/strict';
import test from 'node:test';
import { DataUnavailableError, NativeRenderer } from '@luxalgo/vela';
import { FullHistoryProvider, getArchiveBars, timeframeLabel } from '../src/providers/fullHistoryProvider.ts';
import { chartClock } from '../src/ui/chartClock.ts';
import { earlierReplayClose, randomReplayTime, replayClose, replayCut } from '../src/ui/replayCalendar.ts';
import { TvRenderer } from '../src/ui/timeGrid.ts';

async function mockNq(t, datasets) {
  const timeframes = Object.fromEntries(Object.entries(datasets).map(([tf, rows]) =>
    [tf, { file: `nq/${tf}.json`, gzip: false, bars: rows.length }]));
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === './manifest.json') return Response.json({ nq: { timeframes } });
    const tf = /^\.\/nq\/(\w+)\.json$/.exec(url)?.[1];
    assert.ok(datasets[tf], `Unexpected request: ${url}`);
    return Response.json(datasets[tf]);
  });
  // A page caches its manifest and archives. Give each test its own page's worth of data.
  const mod = await import(`../src/providers/fullHistoryProvider.ts?${encodeURIComponent(t.name)}`);
  return { provider: new mod.FullHistoryProvider(), archive: mod.getArchiveBars };
}

test('90m bars retain complete OHLCV across the Binance 1000-row boundary', async (t) => {
  const start = Date.UTC(2024, 0, 1);
  const halfHour = 30 * 60_000;
  const rows = Array.from({ length: 1002 }, (_, i) => [start + i * halfHour, i + 2, i + 6, i, i + 4, 2]);
  t.mock.method(globalThis, 'fetch', async (url) => {
    const query = new URL(url).searchParams;
    assert.equal(query.get('interval'), '30m');
    const from = Number(query.get('startTime'));
    const to = Number(query.get('endTime'));
    const page = rows.filter(([time]) => time >= from && time <= to);
    return Response.json(page.slice(0, Math.min(1000, Number(query.get('limit')))));
  });

  const provider = new FullHistoryProvider();
  const bars = await provider.getBars('BTCUSDT', '90m', { from: start, to: rows.at(-1)[0], limit: 334 });
  assert.equal(bars.length, 334);
  assert.deepEqual(bars.at(-1), {
    time: start + 999 * halfHour, open: 1001, high: 1007, low: 999, close: 1005, volume: 6,
  });
});

test('calendar months and weeks stay distinct from fixed days and minutes', async (t) => {
  const start = Date.UTC(2024, 1, 1);
  const day = 86_400_000;
  const rows = Array.from({ length: 30 }, (_, i) => [start + i * day, 1, 3, 1, 2, 1]);
  const { provider } = await mockNq(t, { '1D': rows });
  const bars = (tf) => provider.getBars('NQ1!', tf, {});
  const months = await bars('1M');
  assert.deepEqual(months.map(({ time, volume }) => [time, volume]), [[start, 29], [Date.UTC(2024, 2, 1), 1]]);
  const marchCut = replayCut({ timeframe: '1M' }, Date.UTC(2024, 2, 31));
  assert.equal(months.findLast(b => b.time <= marchCut).time, start);
  const fixed = await bars('30d');
  assert.equal(fixed[1].time - fixed[0].time, 30 * day);
  assert.equal((await bars('1w'))[0].time, Date.UTC(2024, 0, 29));
  assert.equal((await bars('7d'))[0].time, start);
  assert.deepEqual(['1', '1M', '30D', '7D', '1W'].map(timeframeLabel), ['1m', '1M', '30d', '7d', '1w']);
});

test('NQ builds minute intervals from exact resolutions and refuses missing seconds', async (t) => {
  const start = Date.UTC(2026, 0, 4, 23); // Sunday 18:00 NY, including the 45m and 90m anchors.
  const rows = (minutes) => Array.from({ length: 180 / minutes }, (_, i) =>
    [start + i * minutes * 60_000, i + 2, i + 4, i + 1, i + 3, 2]);
  const { provider } = await mockNq(t, { '1': rows(1), '2': rows(2), '5': rows(5) });
  const info = await provider.getSymbolInfo('NQ1!');
  assert.equal(info.timeframes.finest, '1');
  for (const [tf, intervals] of [
    ['1', 1], ['2', 1], ['3', 3], ['5', 1], ['8', 4],
    ['10', 2], ['15', 3], ['20', 4], ['30', 6], ['45', 9], ['90', 18],
  ]) {
    assert.ok(info.timeframes.list.includes(tf));
    const [bar] = await provider.getBars('NQ=F', `${tf}m`, { from: start, to: start });
    assert.deepEqual(bar, {
      time: start, open: 2, high: intervals + 3, low: 1, close: intervals + 2, volume: intervals * 2,
    });
  }
  for (const tf of ['1s', '5s', '10s', '15s', '30s']) {
    assert.ok(!info.timeframes.list.includes(tf.toUpperCase()));
    await assert.rejects(provider.getBars('NQ1!', tf, { limit: 1 }), DataUnavailableError);
  }
});

test('NQ hides seconds in the chart picker while retaining native archive access', async (t) => {
  const start = Date.UTC(2026, 0, 5);
  const { provider } = await mockNq(t, { '1S': [
    [start, 10, 13, 9, 11, 5],
    [start + 4000, 11, 14, 10, 14, 6],
    [start + 62000, 12, 12, 10, 11, 2],
  ] });
  const info = await provider.getSymbolInfo('NQ1!');
  assert.equal(info.timeframes.finest, '1');
  assert.ok(info.timeframes.list.every(tf=>!tf.endsWith('S')));
  const bars = await provider.getBars('NQ1!', '5s', {});
  assert.deepEqual(bars, [
    { time: start, open: 10, high: 14, low: 9, close: 14, volume: 11 },
    { time: start + 60000, open: 12, high: 12, low: 10, close: 11, volume: 2 },
  ]);
});

test('NQ 18h and 90m follow NY sessions across DST and stop at the shortened last bar', async (t) => {
  const hour = 3_600_000;
  const opens = [Date.UTC(2025, 2, 6, 23), Date.UTC(2025, 2, 9, 22)];
  const rows = n => opens.flatMap(start => Array.from({ length: 24 * n }, (_, i) =>
    [start + i * hour / n, 10, 12, 9, 11, 1]));
  const { provider } = await mockNq(t, { '60': rows(1), '15': rows(4), '5': [] });
  const halfHours = await provider.getBars('NQ1!', '30', {});
  for (const [tf, span, count, tail] of [['1080', 18, 2, 5], ['90', 1.5, 16, 2]]) {
    const bars = await provider.getBars('NQ1!', tf, {});
    const cell = { symbol: 'CME:NQ1!', timeframe: tf, chart: { data: { resolve: () => ({ ticker: 'NQ1!' }) } } };
    assert.equal(bars.length, count * 2);
    for (const [i, start] of opens.entries()) {
      const last = bars[(i + 1) * count - 1];
      assert.equal(bars[i * count].time, start);
      assert.equal(last.time, start + (count - 1) * span * hour);
      assert.equal(last.volume, tail);
      const close = replayClose(cell, last.time);
      assert.equal(close, start + 23 * hour);
      assert.ok(replayCut(cell, close - 1) < last.time);
      assert.ok(replayCut(cell, close) >= last.time);
      const cut = replayCut(cell, close, '30');
      assert.equal(halfHours.findLast(b => b.time <= cut).time, start + 22.5 * hour);
      const daily = Math.ceil(start / 86_400_000) * 86_400_000;
      assert.equal(replayClose(cell, daily, '1D'), close);
      assert.ok(replayCut(cell, close - 1, '1D') < daily);
      assert.ok(replayCut(cell, close, '1D') >= daily);
    }
  }
});

test('mixed replay gives the NQ close a separate step before the next BTC close', () => {
  const at = hour => Date.UTC(2026, 11, 15, hour);
  const cell = (ticker, timeframe, hour) => ({ chart: {
    data: { resolve: () => ({ ticker }) }, market: { timeframe },
    replay: { state: { nextTime: at(hour) } },
  } });
  const grid = [cell('NQ1!', '1080', 17), cell('NQ1!', '1D', 0), cell('BTCUSDT', '180', 21)];
  assert.equal(earlierReplayClose(grid), at(22));
  assert.equal(earlierReplayClose([...grid, cell('BTCUSDT', '60', 21)]), undefined);
  assert.equal(earlierReplayClose([...grid, cell('BTCUSDT', '30', 21)]), undefined);
});

test('gold reads only the needed annual shards and never substitutes Binance for missing periods', async t => {
  const times = [2022, 2023, 2024].map(year => Date.UTC(year, 11, 30, 12));
  const parts = times.map((time, i) => ({
    file: `xau/${i}`, startUtc: new Date(time).toISOString(), endUtc: new Date(time).toISOString(), bars: 1,
  }));
  const files = [];
  t.mock.method(globalThis, 'fetch', async url => {
    if (url === './manifest.json') return Response.json({ xau: { timeframes: { '5': { parts, startUtc: parts[0].startUtc } } } });
    assert.match(url, /^\.\/xau\/[12]$/);
    files.push(url);
    return Response.json([[times[Number(url.at(-1))], 10, 14, 9, 12, 0]]);
  });
  const mod = await import(`../src/providers/fullHistoryProvider.ts?${encodeURIComponent(t.name)}`);
  const provider = new mod.FullHistoryProvider();
  const bars = await provider.getBars('XAUUSD', '5m', { limit: 2 });
  assert.deepEqual(bars.map(b => b.time), times.slice(1));
  assert.equal((await provider.getBars('XAU', '15m', { to: times[1], limit: 1 }))[0].time, times[1]);
  assert.deepEqual(files, ['./xau/2', './xau/1']);
  for (const tf of ['1s', '1m', '8m']) {
    await assert.rejects(provider.getBars('XAUUSD', tf, {}), DataUnavailableError);
  }
});

test('failed archive reads can retry and a corrected candle reloads even when count is unchanged', async t => {
  const start = Date.UTC(2026, 0, 4, 23);
  let attempts = 0, revision = 0;
  t.mock.method(globalThis, 'fetch', async url => {
    if (url === './manifest.json') return Response.json({ nq: { timeframes: {
      '15': { file: 'nq/15.json', bars: 6, updatedAt: String(revision) },
    } } });
    if (++attempts === 1) return new Response('', { status: 503 });
    return Response.json(Array.from({ length: 6 }, (_, i) => [start + i * 900_000, 10, 13, 9, 10 + revision, 1]));
  });
  const mod = await import(`../src/providers/fullHistoryProvider.ts?${encodeURIComponent(t.name)}`);
  const read = () => mod.getArchiveBars('NQ1!', '90m', {});
  await assert.rejects(read(), /503/);
  assert.equal((await read())[0].close, 10);
  revision++;
  assert.deepEqual([...(await mod.reloadArchives()).changed], ['NQ:15']);
  assert.equal((await read())[0].close, 11);
  assert.equal((await mod.reloadArchives()).changed.size, 0);
  await read();
  assert.equal(attempts, 3);
});

test('random replay draws real candles inside shared history, excluding gaps, bad bars and the last bar', async () => {
  const h = 3_600_000, start = Date.UTC(2024, 0, 1);
  const bars = [0, 1, 3, 6, 7].map(i => ({ time: start + i * h, open: 10, high: 11, low: i === 6 ? 0 : 9, close: 10 }));
  const data = { resolve: () => ({ ticker: 'TEST', provider: 'test' }), providerInstance: () => ({ getBars: () => bars }) };
  const cell = (first, last) => ({ symbol: 'TEST', timeframe: '60', chart: { data, replay: {
    bounds: { first: start + first * h, last: start + last * h },
  } } });
  const ref = cell(0, 7);
  assert.equal(await randomReplayTime(ref, [ref, cell(2, 8)]), bars[2].time);
  await assert.rejects(randomReplayTime(ref, [ref, cell(8, 12)]), /没有共同/);
});

test('replay dates use chart time, including seconds and a change of UTC day', () => {
  const shanghai = chartClock('Asia/Shanghai');
  const instant = Date.UTC(2024, 1, 29, 16, 5, 42);
  assert.equal(shanghai.format(instant), '2024-03-01T00:05:42');
  assert.equal(shanghai.parse('2024-03-01', '00:05:42'), instant);
  assert.equal(chartClock('UTC').parse('2024-02-29', '16:05'), instant - 42_000);
});

test('replay rejects missing DST times and resolves repeated times to the first bar', () => {
  const ny = chartClock('America/New_York');
  assert.equal(ny.parse('2024-03-10', '02:30'), null);
  assert.equal(ny.parse('2024-03-10', '03:30'), Date.UTC(2024, 2, 10, 7, 30));
  assert.equal(ny.parse('2024-11-03', '01:30'), Date.UTC(2024, 10, 3, 5, 30));
});

test('replay context uses real archived bars before the cut, not live-only history', async (t) => {
  const hour = 3_600_000;
  const friday = Date.UTC(2024, 0, 5, 17);
  const monday = Date.UTC(2024, 0, 7, 23);
  const rows = [friday, friday + hour, friday + 2 * hour, friday + 3 * hour, monday, monday + hour]
    .map((time) => [time, 1, 2, 0, 1, 1]);
  const { archive, provider } = await mockNq(t, { '60': rows });
  const range = { to: monday, limit: 2 };
  const context = await archive('NQ1!', '2h', range);
  assert.deepEqual(context.map((bar) => bar.time), [friday + 2 * hour, monday]);
  await assert.rejects(provider.getBars('NQ1!', '90m', range), DataUnavailableError);
  assert.equal(await getArchiveBars('BTCUSDT', '90m', range), null);
});

test('panning skips duplicate readouts but preserves price, live bar, indicator and cursor changes', (t) => {
  let move;
  t.mock.method(NativeRenderer.prototype, 'onCrosshairMove', (callback) => {
    move = callback;
    return () => {};
  });
  const received = [];
  new TvRenderer().onCrosshairMove((event) => received.push(event));
  const start = {
    time: 60_000, price: 102, paneId: 'price', paneKind: 'price',
    ohlc: { time: 60_000, open: 100, high: 103, low: 99, close: 101, volume: 7 },
    values: new Map([['DIF', 1]]),
  };
  const vertical = { ...start, price: 103 };
  const tick = { ...vertical, ohlc: { ...start.ohlc, volume: 8 } };
  const indicator = { ...tick, values: new Map([['DIF', 2]]) };
  const leave = { time: null, price: null, ohlc: null, values: new Map() };
  move(start);
  move(structuredClone(start));
  move(vertical);
  move(tick);
  move(indicator);
  move(leave);
  move(indicator);
  assert.deepEqual(received, [start, vertical, tick, indicator, leave, indicator]);
});

test('ES reads its own archive and builds intervals on the CME session grid', async (t) => {
  const start = Date.UTC(2024, 0, 8, 14);
  const rows = Array.from({ length: 12 }, (_, i) => [start + i * 300_000, i + 2, i + 6, i, i + 4, 2]);
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === './manifest.json') return Response.json({ nq: { timeframes: {} }, es: { timeframes: { 5: { file: 'es/5.json', gzip: false, bars: rows.length } } } });
    assert.equal(url, './es/5.json');
    return Response.json(rows);
  });
  const mod = await import(`../src/providers/fullHistoryProvider.ts?${encodeURIComponent(t.name)}`);
  const provider = new mod.FullHistoryProvider();
  const quarter = await provider.getBars('ES1!', '15', {});
  assert.deepEqual(quarter.map(({ time, high, low, volume }) => [time - start, high, low, volume]),
    [[0, 8, 0, 6], [900_000, 11, 3, 6], [1_800_000, 14, 6, 6], [2_700_000, 17, 9, 6]]);
  assert.equal((await provider.getSymbolInfo('ES=F')).timeframes.finest, '5');
  // ES still feeds the rolling SPX but is no longer a listed symbol of its own.
  assert.ok(!(await provider.listSymbols()).some(({ ticker }) => ticker === 'ES1!'));
  await assert.rejects(provider.getBars('ES1!', '1', { limit: 1 }), DataUnavailableError);
});

test('archives page backward in contiguous chunks until the oldest bar', async (t) => {
  const start = Date.UTC(2024, 0, 8, 14);
  const rows = Array.from({ length: 2500 }, (_, i) => [start + i * 300_000, i + 2, i + 6, i, i + 4, 2]);
  t.mock.method(globalThis, 'fetch', async (url) => {
    if (url === './manifest.json') return Response.json({ nq: { timeframes: {} }, es: { timeframes: { 5: { file: 'es/5.json', gzip: false, bars: rows.length } } } });
    return Response.json(rows);
  });
  const mod = await import(`../src/providers/fullHistoryProvider.ts?${encodeURIComponent(t.name)}`);
  const provider = new mod.FullHistoryProvider();
  const times = [];
  let to = rows.at(-1)[0];
  for (let page = 0; page < 10; page++) {
    const chunk = await provider.getBars('ES1!', '5', { to, limit: 1000 });
    if (!chunk.length) break;
    times.unshift(...chunk.map(bar => bar.time));
    to = chunk[0].time - 1;
  }
  const all = await provider.getBars('ES1!', '5', {});
  assert.ok(all.length > 1000 && all.length < rows.length);
  assert.deepEqual(times, all.map(bar => bar.time));
  assert.deepEqual(await provider.getBars('ES1!', '5', { to, limit: 1000 }), []);
});

test('only tokenized QQQ is listed as a Binance stock that opens on 1m', async () => {
  const provider = new FullHistoryProvider();
  const listed = (await provider.listSymbols()).filter(({ type }) => type === 'stock');
  assert.deepEqual(listed.map(({ ticker }) => ticker), ['QQQBUSDT']);
  const info = await provider.getSymbolInfo('qqqbusdt');
  assert.equal(info.type, 'stock');
  assert.equal(info.session, '24x7');
  assert.equal(info.timeframes.default, '1');
  assert.deepEqual((await provider.listSymbols()).map(s=>s.ticker).sort(), ['BTCUSDT','NQ1!','QQQBUSDT','SPX','XAUUSD']);
});
import { composeSpx, cashHours } from '../src/providers/spxComposite.ts';

test('rolling SPX shifts ES to cash levels outside the bell',()=>{
  const day=Date.UTC(2026,11,28);
  const {start,end}=cashHours(day);
  assert.equal(start,day+870*60000);
  const bar=(time,close)=>({time,open:close,high:close,low:close,close,volume:1});
  const times=[start-60000,start,end-60000,end];
  const es=times.map((time,i)=>bar(time,6000+i));
  const result=composeSpx([bar(start,5950),bar(end-60000,5951)],es,1,1);
  // ES sits 51 points above cash, so the pre-open and after-close bars meet the cash minutes without a gap.
  assert.deepEqual(result.map(b=>b.close),[5949,5950,5951,5952]);
  // A changed basis (here a roll) applies from the next CME session at 18:00 New York, not at the bell.
  const next=cashHours(day+86400000);
  const overnight=Date.UTC(2026,11,29,0);
  const rolled=composeSpx(
    [bar(start,5950),bar(end-60000,5951),bar(next.start,5955)],
    [bar(start,6001),bar(end-60000,6002),bar(end,6003),bar(overnight,6040),bar(next.start,6045)],1,1);
  assert.deepEqual(rolled.map(b=>b.close),[5950,5951,5952,5950,5955]);
  assert.equal(cashHours(Date.UTC(2026,6,6)).start,Date.UTC(2026,6,6,13,30));
  const half=cashHours(Date.UTC(2026,11,24));
  assert.equal(half.end,Date.UTC(2026,11,24,18));
  const result2=composeSpx([bar(half.start,5950)],[bar(half.start,6000),bar(half.end,6010)],5,5);
  assert.deepEqual(result2.map(b=>b.close),[5950,6010]);
});
import { shareSavedLines } from '../src/ui/globalLines.ts';
test('old layouts share price and time lines only within a symbol',()=>{
  const h={id:'a',type:'hline',paneId:'price',anchors:[{time:100,price:20}]};
  const v={id:'b',type:'vline',paneId:'price',anchors:[{time:200,price:10}]};
  const cell=(symbol,...drawings)=>({symbol,drawings:{version:1,drawings}});
  const state={charts:[cell('BTC:BTCUSDT',h),cell('BTCUSDT',v),cell('CBOE:SPX')]};
  shareSavedLines(state);
  shareSavedLines(state);
  assert.deepEqual(state.charts.map(c=>c.drawings.drawings.map(d=>d.type)),[['hline','vline'],['hline','vline'],[]]);
});
import { prepareLayout } from '../src/ui/layouts.ts';
test('saved ES charts open as the rolling SPX, keeping timeframes but not ES-priced lines',()=>{
  const charts=['6D','1D','720','360','180'].map((timeframe,i)=>({id:'c'+i,symbol:i?'CME:ES1!':'ES=F',timeframe,drawings:{version:1,drawings:[{id:'one',type:'hline',anchors:[{time:123,price:6000}]}]}}));
  prepareLayout({layout:'five-replay',charts});
  assert.ok(charts.every(c=>c.symbol==='CBOE:SPX'&&c.drawings===undefined));
  assert.deepEqual(charts.map(c=>c.timeframe),['6D','1D','720','360','180']);
});
import { germanTime } from '../src/ui/chartClock.ts';
test('German quote times and restored layouts follow Berlin DST',()=>{
  assert.equal(germanTime(Date.UTC(2026,0,2,14,30)),'01-02 15:30 CET');
  assert.equal(germanTime(Date.UTC(2026,6,2,13,30)),'07-02 15:30 CEST');
  const state={timezone:'Etc/UTC',charts:[]};
  prepareLayout(state);
  assert.equal(state.timezone,'Europe/Berlin');
});

import { TIMEFRAMES } from '../src/providers/fullHistoryProvider.ts';
import { SPX_TIMEFRAMES } from '../src/providers/ibkrSpx.ts';
import { singleLayoutState } from '../src/ui/layouts.ts';
import { spxRegularAt } from '../src/providers/spxComposite.ts';
test('single layout is isolated, preserving selected chart and its pane geometry',()=>{
  const base={version:1,layout:'five-replay',activeCellId:'c3',charts:[
    {id:'c1',symbol:'CBOE:SPX',timeframe:'60'},
    {id:'c3',symbol:'CBOE:SPX',timeframe:'20',ext:{'macd.paneHeights':[.6,.4]}},
    {id:'c5',symbol:'CBOE:SPX',timeframe:'180'}]};
  const single=singleLayoutState(base);
  assert.equal(single.layout,'1');
  assert.equal(single.activeCellId,'c3');
  assert.deepEqual(single.charts,[base.charts[1]]);
  single.charts[0].ext['macd.paneHeights'][0]=.8;
  assert.equal(base.charts[1].ext['macd.paneHeights'][0],.6);
  assert.equal(base.layout,'five-replay');
});
test('20 minute chart is available and old seconds are migrated across saved layouts',()=>{
  assert.equal(TIMEFRAMES[0],'1'); assert.ok(TIMEFRAMES.includes('20'));
  assert.ok(SPX_TIMEFRAMES.includes('20')); assert.ok(!TIMEFRAMES.some(tf=>tf.endsWith('S')));
  const state={layout:'1',charts:[{id:'c1',timeframe:'5S'}],timeframeFavorites:['1S','1','5']};
  prepareLayout(state);
  assert.equal(state.charts[0].timeframe,'1');assert.deepEqual(state.timeframeFavorites,['1','5','20']);
});
test('cash-only minute gaps and stale ES tail retain actual cash candles',()=>{
  const stamp=t=>Date.parse('2026-12-31T'+t+':00Z');
  const bar=(time,close)=>({time,open:close,high:close+1,low:close-1,close,volume:1});
  const cash=[bar(stamp('14:30'),7300),bar(stamp('14:31'),7301),bar(stamp('15:09'),7311)];
  const es=[bar(stamp('14:02'),7360),bar(stamp('14:03'),7361)];
  assert.equal(composeSpx(cash,es,1,1).at(-1).time,stamp('15:09'));
  assert.equal(composeSpx(cash,es,20,1).at(-1).close,7311);
  assert.ok(spxRegularAt(stamp('14:30')));assert.ok(!spxRegularAt(stamp('21:00')));
});
