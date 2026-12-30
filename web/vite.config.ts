import { defineConfig, normalizePath } from 'vite';
import { execFile } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { promisify } from 'node:util';

const publicDir = path.resolve(__dirname, '../data');
const run = promisify(execFile);

async function refreshMarkets() {
  const { stdout } = await run('python', ['-B', '-X', 'utf8', path.resolve(__dirname, '../scripts/market_sync.py')], {
    cwd: path.resolve(__dirname, '..'), windowsHide: true, timeout: 120_000, encoding: 'utf8',
  });
  return JSON.parse(stdout);
}

export default defineConfig({
  base: './',
  publicDir,
  plugins: [{
    name: 'local-market-data',
    configureServer(server) {
      let pending: Promise<unknown> | undefined;
      server.middlewares.use('/api/market-refresh', async (req, res) => {
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.setHeader('Cache-Control', 'no-store');
        const host = req.headers.host ?? '';
        if (req.method !== 'POST' || req.headers['x-macd-refresh'] !== '1'
            || !/^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$/.test(host)
            || req.headers.origin !== `http://${host}`
            || !['127.0.0.1', '::1', '::ffff:127.0.0.1'].includes(req.socket.remoteAddress ?? '')) {
          res.statusCode = 403;
          res.end(JSON.stringify({ error: '仅限本机工作台更新行情' }));
          return;
        }
        try {
          pending ??= refreshMarkets().finally(() => { pending = undefined; });
          res.end(JSON.stringify(await pending));
        } catch (error) {
          server.config.logger.error(`行情同步失败：${error}`);
          res.statusCode = 502;
          res.end(JSON.stringify({ error: '行情进程失败，详情见本地服务终端' }));
        }
      });
      // Local stand-in for market-worker.mjs: ?cloud then runs the Yahoo-backed rolling SPX locally.
      const yahooSymbols: Record<string, string> = { SPX: '^GSPC', NQ: 'NQ=F', ES: 'ES=F' };
      const yahooRanges: Record<string, string> = { '1m': '7d', '5m': '60d', '1h': '730d', '1d': '10y' };
      server.middlewares.use('/api/market', async (req, res) => {
        const url = new URL(req.url ?? '', 'http://localhost');
        const symbol = yahooSymbols[url.searchParams.get('symbol') ?? ''];
        const interval = url.searchParams.get('interval') ?? '';
        res.setHeader('Content-Type', 'application/json; charset=utf-8');
        res.setHeader('Cache-Control', 'no-store');
        if (!symbol || !yahooRanges[interval]) {
          res.statusCode = 400;
          res.end(JSON.stringify({ error: 'Unsupported market' }));
          return;
        }
        try {
          const endpoint = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?range=${yahooRanges[interval]}&interval=${interval}`;
          const response = await fetch(endpoint, { headers: { Accept: 'application/json', 'User-Agent': 'Mozilla/5.0' } });
          if (!response.ok) throw new Error(`Yahoo HTTP ${response.status}`);
          const result = (await response.json()).chart.result[0];
          const q = result.indicators.quote[0];
          const bars = (result.timestamp as number[])
            .map((t, i) => [t * 1000, q.open[i], q.high[i], q.low[i], q.close[i], q.volume?.[i] ?? 0])
            .filter(row => row.slice(1, 5).every(p => Number.isFinite(p) && p > 0));
          res.end(JSON.stringify({ bars, asOf: result.meta.regularMarketTime * 1000 || bars.at(-1)?.[0] }));
        } catch (error) {
          res.statusCode = 503;
          res.end(JSON.stringify({ error: String(error) }));
        }
      });
      server.middlewares.use('/momentum-review.html', (_req, res) => {
        const review = path.resolve(__dirname, '../output/momentum/review.html');
        res.setHeader('Cache-Control', 'no-store');
        if (!existsSync(review)) {
          res.statusCode = 404;
          res.setHeader('Content-Type', 'text/plain; charset=utf-8');
          res.end('请在项目根目录运行 python scripts/dynamic_review.py');
          return;
        }
        res.setHeader('Content-Type', 'text/html; charset=utf-8');
        res.end(readFileSync(review));
      });
      // Only the local dev server advertises imported data. Public builds use data/ unchanged.
      const local = path.join(__dirname, 'nq-local');
      server.middlewares.use('/manifest.json', (_req, res, next) => {
        if (!existsSync(path.join(local, 'NQ_1s.json.gz'))) return next();
        const manifest = JSON.parse(readFileSync(path.join(publicDir, 'manifest.json'), 'utf8'));
        manifest.nq.timeframes['1S'] = JSON.parse(readFileSync(path.join(local, 'metadata.json'), 'utf8'));
        res.setHeader('Content-Type', 'application/json');
        res.setHeader('Cache-Control', 'no-store');
        res.end(JSON.stringify(manifest));
      });
    },
  }],
  resolve: {
    alias: {
      '@strategies': path.resolve(__dirname, '..'),
    },
  },
  server: {
    proxy: { '/api/ibkr': { target: 'http://127.0.0.1:8765', changeOrigin: true } },
    // The refresh control updates the affected charts in place; an HMR reload would lose replay.
    watch: { ignored: [`${normalizePath(publicDir)}/**`] },
    fs: {
      allow: [path.resolve(__dirname, '..')],
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
  },
});
