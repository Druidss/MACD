# BTC / NQ Supercharts 浏览器版策略工作台

基于 `@luxalgo/vela` + `@luxalgo/vela-pinets` + `pinets` 构建的 TradingView Supercharts Dark 风格浏览器看盘、策略回测与画线标注终端。

## 功能概览

- **TradingView Supercharts Dark 样式**：完整还原 `#131722` 画布、`#1E222D` 工具栏/侧边栏、`#089981` / `#F23645` 涨跌柱与 `#2962FF` 强调色；内置左侧 79 种画线标注/磁吸/测距工具、右侧对象树与数据窗口、顶部多图分屏布局及中文界面。
- **仓库内置 BTC 全时间线历史 K 线 + 0 延迟实时续接**：
  - `1D`：`2010-08-18 ~ 至今`（附 `2009-01-03` 创世块记录，拼接 Blockchain.com + Yahoo `BTC-USD` + Binance `BTCUSDT`）
  - `4H` / `1H`：`2017-08-17 ~ 至今` 完整 Binance 历史（自动前端重采样支持 `2H / 6H / 12H / 16H / 2D / 3D / 4D / 1W / 1M`）
  - 浏览器打开后自动拉取 Binance 增量并接入 WebSocket 0 延迟实时行情（若网络受限则自动降级为 REST 轮询 / 离线模式）。
- **NQ1! 纳指期货（`CME:NQ1!`）**：内置 `2000-09-18 ~ 至今` 26 年日线与近 2 年 1H 免费延迟档案。
- **底部策略测试器 & Pine 编辑器**：
  - 全量 `1H + 4H` 历史秒级对比 **`EMA 21/52`（原版 [MACD.pine](../MACD.pine)）** vs **`EMA 26/52`**；
  - 点击任意交易行自动跳转定位到对应 K 线；
  - 支持直接编辑 Pine Script v5/v6 并实时编译运行到图表，支持画线标注与工作区 JSON 导出/导入备份。

## 本地运行

```powershell
# 1. 更新仓库内的 BTC / NQ 全时间线历史数据（可选）
python scripts\fetch_btc_history.py

# 2. 启动本地浏览器开发服务器
cd web
npm install
npm run dev
```

## 部署到 GitHub Pages

推送分支 `feat/vela-tv-web` 或合并到 `main` 后，在 GitHub 仓库 `Settings -> Pages -> Build and deployment -> Source` 选择 **GitHub Actions**，工作流 [deploy-web.yml](../.github/workflows/deploy-web.yml) 会自动构建并部署。
