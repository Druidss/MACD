# BTC / NQ / XAU Supercharts 浏览器版策略工作台

基于 `@luxalgo/vela` + `@luxalgo/vela-pinets` + `pinets` 构建的 TradingView Supercharts Dark 风格浏览器看盘、策略回测与画线标注终端。

## 功能概览

- **图表布局**：顶部显示品种图标、周期、指标、回放和多图布局；左侧保留画线、磁吸、测距工具，右侧不再显示对象树和数据窗口按钮。时钟、时区和图表设置与底部策略标签共用一行。
- **BTC 历史 K 线与实时行情**：
  - `1d`：`2010-08-18 ~ 至今`（附 `2009-01-03` 创世块记录，拼接 Blockchain.com + Yahoo `BTC-USD` + Binance `BTCUSDT`）
  - `4h` / `1h`：自 `2017-08-17` 起的 Binance 历史。秒线和分钟线需联网获取。
  - 原生周期通过 Binance WebSocket 续接，连接失败时改用 REST 轮询；其他周期按更短的完整周期合成并轮询更新，例如 `90m` 由三根 `30m` 合成。
- **NQ1! 纳指期货（`CME:NQ1!`）**：使用 Yahoo Finance `NQ=F` 延迟档案，不是 CME 实时行情。支持从 `1m` 到 `1M` 的 33 个周期，点「全历史数据 & 标注」查看各档案的实际范围。
  - 按可整除的最长原生周期合成：`1m → 1m / 3m`、`2m → 2m / 8m`、`5m → 5m / 10m`、`15m → 15m / 30m / 45m / 90m`。整小时周期来自小时线，日、周、月来自 `2000-09-18` 起的日线。
  - 盘中按纽约时间 18:00 开盘、次日 17:00 收盘，随夏令时调整。常规交易日的 `18h` 末根只有 5 小时，`90m` 末根只有 30 分钟。缺数据的历史分桶不补造。
  - Yahoo 的 `1m` 最多回看 30 天，`2m / 5m / 15m` 查询近 60 天，`1h` 查询近 730 天。实际返回可能更短。更新保留已积累的历史。`NQ=F` 的换月与结算口径可能与其他连续合约不同。少数早期日线的开盘或收盘价在源数据的高低范围之外，保留原始值。
  - Yahoo 不提供 `1s`。仅在导入真实的本地 NQ 秒线后才启用 `1s / 5s / 10s / 15s / 30s`，不会用分钟线倒推秒线。
- **ES1! 标普期货（`CME:ES1!`）**：使用 Yahoo Finance `ES=F` 延迟档案，不是 CME 实时行情，档案自 `2026-01-01` 起。与 NQ 共用 CME 会话和周期合成规则，可用 `5m` 到 `1M`。`1D` 与 `1h` 覆盖全年；Yahoo 只提供近 60 天的 `5m / 15m`，更早的分钟线需另行导入。ES 暂未接入「更新行情」，需手动更新。
- **QQQ / SPY（`BINANCE:QQQBUSDT`、`BINANCE:SPYBUSDT`）**：币安现货的代币化美股 ETF，24/7 交易，价格跟踪 ETF，不是交易所成交价。QQQ 自 `2026-06-30`、SPY 自 `2026-07-07` 起提供 `1s` 到 `1d`，由浏览器直连币安 REST / WebSocket 实时更新，不需要服务器。流动性薄，许多 1 分钟 K 线开高低收相同（该分钟无成交）。没有更早的历史。
- **分块加载**：图表一次请求最多 20,000 根 K 线。超过一个约 1 万根的区块后，Vela 先绘制最近的窗口，图表即可操作，再向前分批补齐更早的 K 线并保持视口。合成周期按源档案缓存，回补期间不会重复计算。1 分钟图的 20,000 根约 14 天，更长的跨度用 `1h` 或 `1d`。
- **现货黄金（`SPOT:XAUUSD`）**：[rescoto 的 CC0 五分钟档](https://www.kaggle.com/datasets/rescoto/gold-spot-xauusd-5-minute-ohlc-candles)按年加载，剔除零振幅记录，不虚构成交量。`5m` 及其整倍数的分时历史覆盖 2003-05-05 至 2026-04-29，整小时周期使用归档 `1h`。日线按纽约 17:00 分日，最后一个不完整交易日起用新浪 XAU 日线续接。Swissquote 买卖价单列时间戳，不把报价或日线填成分钟 K 线。
- **主图均线**：EMA6 白色 1px、EMA26 橙色 1px、EMA52 蓝色 2px。原布局首次打开会替换旧 EMA21/52 叠加，保留画线、其他指标设置和周期收藏。
- **经典 MACD 副图**：四色柱值为 `2 × (DIF − DEA)`，不改变两条曲线、策略信号和回测算法。
- **底部策略测试器 & Pine 编辑器**：
  - 打开或刷新页面时默认折叠，点任一底部标签或「展开」即可打开。折叠后仍可使用时钟、时区和图表设置；
  - 独立回测仍可用 `1h + 4h` 历史对比 **`EMA 21/52`（原版 [MACD.pine](../MACD.pine)）** 与 **`EMA 26/52`**，不再默认把策略交易标记叠到图上；
  - 点击任意交易行自动跳转定位到对应 K 线；
  - 支持直接编辑 Pine Script v5/v6 并实时编译运行到图表，支持画线标注与工作区 JSON 导出/导入备份。

## 图表操作

- **切换周期**：桌面端周期按钮与其他工具并排显示。空间不足时在周期栏上滚动鼠标滚轮，或点下拉箭头查看全部周期、用星标调整收藏。`1m` 是一分钟，`1M` 是自然月，`1w` 从周一开始；`7d`、`30d`、`60d` 是按 UTC 对齐的固定天数。

  ```text
  1s 5s 10s 15s 30s
  1m 2m 3m 5m 8m 10m 15m 30m 45m 90m
  1h 2h 3h 4h 6h 8h 12h 16h 18h
  1d 2d 3d 4d 5d 6d 7d 8d 10d 15d 30d 60d 1w 1M
  ```

- **拖动与缩放**：启动时检测 WebGL2。浏览器不支持或报告严重性能限制时，自动改用 Canvas2D，无需修改浏览器设置。高分屏下保留原生分辨率，竖网格只绘制一行并纵向铺满图表，导出 PNG 时按完整高度绘制。
- **网格**：BTC `1h` 图默认每格一天（24 根 K 线，约 44.6 CSS 像素）。可自由缩放和平移，在图表设置中调整网格颜色或显示状态。
- **垂直线文字**：在左侧「线条」中选择「垂直线」，单击图表放置。选中后点浮动工具栏的 `T` 或齿轮，在文字框中输入标注并设置颜色、字号等。标注随工作区保存。
- **K 线回放**：点「回放」，直接点选历史 K 线，或点「日历选点」选择日期和时间，再点「开始回放」。也可输入 `YYYY-MM-DD`，或点日历顶部的年、月快速切换。
  - 日内周期按图表时区定位到包含所选时间的 K 线，秒线可指定秒数。日线及更长周期按图表的 UTC 日期定位。休市、缺失数据、最新一根及未来时间不能作为起点。
  - 「随机 K 线」从真实历史 K 线中选起点，不随机生成价格。NQ、XAU 档案和 BTC 整小时及更长周期可以回到已加载范围之前；深历史会临时加载一段含指标预热的行情，退出后还原。仅在线提供的周期使用图表已加载的范围。
  - 点「下一根」单步前进，或选择 `0.5× / 1× / 2× / 4× / 8×` 播放（`1×` 每秒一根）。支持暂停、重选起点。按 `Esc` 关闭日历，选点时按 `Esc` 取消回放。退出或播完后恢复最新行情。
- **五图练习**：点「回放 → 五图独立」，或直接打开 [BTC](http://127.0.0.1:5173/?replay=5) · [NQ](http://127.0.0.1:5173/?replay=5&market=NQ1!) · [黄金](http://127.0.0.1:5173/?replay=5&market=XAUUSD)。上三格 `6d / 1d / 12h`，下两格 `6h / 3h`。练习布局不覆盖常规工作台。
  - 独立模式点选任意格或从「当前回放图」切换，分别控制品种、周期、起点、速度、暂停与「结束本图」。「各图随机」给各格分配不同的随机起点。
  - 「同步回放」按共有历史选点。单步和自动播放都推进到下一次实际收盘，只显示当时已收盘的 K 线。例如 NQ `18h` 尾盘先于 BTC `3h` 收盘时，该步只更新先收盘的图。切换模式会结束当前回放；「退出回放」恢复全部图表。
- **截图**：按 `Ctrl+Shift+S` 或点相机按钮下载图表 PNG，包含指标、网格和画线。编辑文字时不触发快捷键。

## 本地运行

```powershell
# 1. 按需增量更新已有行情（也可启动网站后点「更新行情」）
python -B -X utf8 scripts\market_sync.py

# 2. 启动本地浏览器开发服务器
cd web
npm install
npm run dev
```

在 `web` 目录下用 Node.js 22.6+ 运行 `npm test` 可离线验证周期聚合、回放时区、随机选点、缓存失效与十字线读数；`npm run build` 执行类型检查并构建生产版本。在仓库根目录运行 `python -B -X utf8 -m unittest discover -s tests -p "test_*.py"` 可离线检查行情更新和动能交割单。

### 手动与自动更新

- [本地工作台](http://127.0.0.1:5173/)底部「更新行情」调用本机 `POST /api/market-refresh`。前台首次约 8 秒后检查，之后每次完成约 1 分钟后再检查；后台或打开回放栏时暂停，恢复时补查已到期的更新。静态部署不提供本地写入接口。
- 增量更新保留旧历史并覆盖重叠时间戳。来源单独报错，失败项保留原行情，其他成功项继续更新。底栏和「全历史数据 & 标注」显示状态与覆盖范围。行情更新不改写已生成的交割单。
- 更新器需要 Python 3.11+ 和时区数据（Windows 缺失时用 `python -m pip install tzdata`）。需要重建时，`python scripts\fetch_btc_history.py` 下载 BTC / NQ；`python scripts\market_sync.py --seed-gold` 单独初始化黄金历史，已有档案无需重下。
- BTC 使用 Binance 公开 REST / WebSocket，无需账户插件。未连接 IBKR TWS / Gateway 或已授权的 CME 实时源；公开档案不能提供完整的逐笔、秒级或逐合约历史。

### 动能交割单与四图复盘

在仓库根目录运行 `python -B -X utf8 scripts\dynamic_review.py` 刷新[交割单](../output/momentum/review.html)。启动开发服务后打开[动能复盘](http://127.0.0.1:5173/momentum-review.html)。列表按入场时间排序，显示单号、UTC 入场与离场时间和单笔收益；详情首两行写明入场、离场的时间、价格与原因。底部按当前筛选分品种显示已平简单收益率与全额滚仓收益率，浮动另列。勾选「成交数据」再看统计。单号由品种和实际开盘成交的 UTC 分钟时间戳组成，旁边写出对应时间；反手单、止损后重新入场的原单和对冲单可直接跳转。

[对冲单](http://127.0.0.1:5173/momentum-review.html?book=3)是核心单持仓时，小级别反向两层结构不足以反转核心级别而开的部分仓位短单，单独记账，不与核心单合并滚仓。无已平仓时显示「—」。[NQ 18h → 90m → 30m](http://127.0.0.1:5173/momentum-review.html?probe=NQ) 等观察不算成交。橙线标慢线归带，紫线标快线再起，所选时刻在四格共享。

点「嵌套定位」或「分立复测」看结构极值，点「入场」「离场」看实际成交。选中阶段后点「四图定位」，例如 [32h 阶段三的隐形再抽](http://127.0.0.1:5173/momentum-review.html?trade=BTC-29050560&at=hidden&split=1)，或 [4D 下跌终结的 18h 同圈复测](http://127.0.0.1:5173/momentum-review.html?trade=BTC-29710800&at=structure&split=1)。四格读取报告内的历史 K 线，不接实时行情、不改写常用布局；标线贯穿价格和 MACD，拖动后用「重新校准」还原。阶段三可对照 18h 反抽与 6D 归轴，二者不算额外的嵌套层。

[NQ 动能回测](../docs/momentum/README.md)用 Yahoo 小时线成交，BARS 和 Yahoo 分开提供 15m、30m、45m、90m 的结构证据。图下可展开[持仓期间未另开仓的信号](http://127.0.0.1:5173/momentum-review.html?trade=NQ-29582280&at=entry)，区分同向不加仓、止损上移、开对冲单与级别不符。经第一代传递的单子在「嵌套定位」中用紫线标第一代再离轴，黄线为单间 U2 起点。

### 更新 NQ 数据

在仓库根目录运行 `python scripts\fetch_btc_history.py --nq-only`，只更新 NQ，不重新下载 BTC。定期运行可逐步积累分钟历史。刷新浏览器后加载新档案。

若已有获授权的 NQ 秒线，可运行 `python scripts\fetch_btc_history.py --nq-1s-csv "C:\行情\NQ_1s.csv"`，无需联网。CSV 首行须为 `time_ms,open,high,low,close,volume`，按 UTC 开盘时间（毫秒）严格递增，一行一根真实秒线。导入替换 `web\nq-local` 的本地秒线档案。刷新 `npm run dev` 打开的页面即可使用，数据不会写入公共清单或打包到生产版本。

### 更新 ES 数据

在仓库根目录运行 `python scripts\fetch_btc_history.py --es-only`，只更新 ES。默认保留 `2026-01-01` 起的数据，用 `--es-since YYYY-MM-DD` 指定起点。Yahoo 的 `5m / 15m` 只回看 60 天，重复运行会保留已积累的历史。刷新浏览器后加载新档案。

## 部署到 Vercel

不需要 `vercel.json`，Vercel 会识别为 Vite 项目（安装 `npm install`，构建 `npm run build`，输出 `dist`）。不要在仓库里加会 `cd web` 的配置：Root Directory 是 `web` 时，构建本来就在 `web` 目录里运行。

1. 在 [vercel.com/new](https://vercel.com/new) 用 GitHub 账号导入 `Druidss/MACD`，**Root Directory 设为 `web`**，Production Branch 选 `feat/vela-tv-web`；
2. 在项目 Settings → General → Root Directory 下，打开 **Include source files outside of the Root Directory in the Build Step**。网页的历史数据放在仓库根目录的 `data/`（`vite.config.ts` 的 `publicDir: ../data`），关掉它会得到一个没有数据的空站点；
3. 之后每次推送自动重新构建并部署。

线上是纯静态站点：BTC、ETH、SOL、BNB、QQQ、SPY 由浏览器直连币安实时更新；NQ、ES、黄金只显示构建时的档案，不提供「更新行情」。Vercel Hobby 的定时任务每天最多一次，不适合做分钟级刷新，需要更新这三者时重新推送数据即可。

## 部署到 GitHub Pages

推送分支 `feat/vela-tv-web` 或合并到 `main` 后，在 GitHub 仓库 `Settings -> Pages -> Build and deployment -> Source` 选择 **GitHub Actions**，工作流 [deploy-web.yml](../.github/workflows/deploy-web.yml) 会自动构建并部署。
