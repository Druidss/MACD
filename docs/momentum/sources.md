# 资料与口述更正

## 复核顺序

1. [六份作业](homework.md)和[《K线动能理论》页码](book.md)给出原始口径。重点看第一周第四次第 2–9 页，区分大到小定位和小到大传递。原始作业保存在用户下载目录“作业”，扫描书在用户文档目录。
2. 本人更正优先。单间比较一律使用 DIF。DEA 看归零与线段。两次独立归轴和多次分立跳空允许次四等效次三。到 4 日压力时，2 日和 1 日可为单圈，向下找 12 小时单间或 6 小时 V 反。V 反候选看近轴与多次分立跳空，严格确认看两次归轴、反向放量和突破 EMA21。
3. Figma 用于理解具体入场类别，Notion 仅提供均线辅助。量化参数和成交假设见 [实现说明](implementation.md)。

## Figma MCP 只读快照

[ss2026](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-134) 中的 [文本快照](figma.json) 保留页面、画板、文本节点 ID，按 2026-12-17 读取。仅检查该文件中相关页面。未采集其他账户文件。图层和周标题不足以还原精确成交时间。

- [走势分析框架](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2141-1041) 共 47 个文本节点。1058 归轴参照慢线，1075 单间比较快线，1078 提到多次回轴和 V 反，1734 举例 4h 内部由 30m 推动。
- [BTC 2026 回测](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-134) 共 54 个带文字的顶层画板、273 个文本节点。18 个文字恰为“买点”或“卖点”的标签分布在 10 个画板，同一笔常在两个级别重复标注。KW1 没有明确起日，余下 9 个按日期窗口[复核](../../output/momentum/markups.md)。
- [旧 BTC 回测](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=1267-3953) 仅保留趋势买卖点 5 个相关画板。单堆首缩、多堆缩后首放、突破均线组属于不同入场类型，目前没有合成一个信号。个别固定价格与柱高只保留在资料快照。

| 画板 | 用于判别 |
|---|---|
| [KW1](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-135) | 12h 与 6h 两层结构，零轴黏合后仍有震荡 |
| [KW3](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-152) | 标题与图上为 6h，文字写 12h。1h 走底、突破后回踩。[原图](examples/kw3.png) |
| [KW9](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-276) | 30m 原注为非背离直接穿，不能当作双层单间正例 |
| [KW18-2](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-499) | 16h 收敛，内部 2h 走底，仍有 4 日压力 |
| [KW19](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-515) 与 [KW20](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-535) | 4 日压力，16h 及 16h 内 4h 卖点。作业另以 12h 拆解 |
| [KW24](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-611) | 4h 内部有单间，未必属于 16h → 4h 同一轮嵌套 |

## 双级别 V 反

[用户截图](examples/v-90m-30m.png) 为 FXCM 标普 500，图示 2026-12-16 22:35 UTC+1。本人标定右侧 90m 与 30m 同为向上 V 反。图示 90m DIF −9.04、DEA −20.06，30m DIF 13.06、DEA 8.17。两层可以分处零轴两侧。静态截图无法确认每根收盘、起动先后或所有归轴次数。保留人工标注，不把 FXCM 数据并入 BTC/NQ，不把截图自带 long/short 箭头作为订单。

## 均线辅助

- [EMA21 均线组策略报告](https://www.notion.so/ema21-265ee00761118054b8ecf46366df4968?source=copy_link) 的趋势环境参考 EMA21、55、100 排列及价格对 EMA200 的位置，回踩与实体收复为触发参考。
- [双均线策略](https://www.notion.so/307ee007611180dc8105d936a3371388?source=copy_link) 区分环境、位置和入场，观察通道拐头、突破和回踩。此处采用分层思路，EMA21 作辅助，不机械叠加全部均线条件。

## 新对话

使用项目技能 [$momentum-review](../../.agents/skills/momentum-review/SKILL.md)。复盘先读上述更正，再看本级状态、上级压力与内部归属。保留每笔拦截的可核对证据。
