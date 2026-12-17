import { defineConfig } from 'vite';
import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';

export default defineConfig({
  base: './',
  publicDir: path.resolve(__dirname, '../data'),
  plugins: [{
    name: 'momentum-review',
    configureServer(server) {
      server.middlewares.use('/momentum-review.html', (_req, res) => {
        const review = path.resolve(__dirname, '../output/momentum/review.html');
        res.setHeader('Cache-Control', 'no-store');
        if (!existsSync(review)) {
          res.statusCode = 404;
          res.setHeader('Content-Type', 'text/plain; charset=utf-8');
          res.end('请在项目根目录运行 python scripts/momentum_data.py 和 python scripts/replay_momentum.py');
          return;
        }
        res.setHeader('Content-Type', 'text/html; charset=utf-8');
        res.end(readFileSync(review));
      });
    },
  }],
  resolve: {
    alias: {
      '@strategies': path.resolve(__dirname, '..'),
    },
  },
  server: {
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
