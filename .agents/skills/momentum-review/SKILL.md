---
name: momentum-review
description: 在 MACD 项目复核 BTC、NQ 的动能交易系统。涉及作业、Figma 复盘、归零轴、单间背离、次四等效次三、V 反、多级别 Pine 与回测一致性时使用。
---

从仓库根目录读取 docs/momentum/README.md，再按需读 book.md、homework.md、figma.json 和 data.md。用 docs/momentum/sources.md 区分原始资料、本人更正和模型假设。原型 BTC_Dynamic.pine 仅保留作对照。

先说明上层支撑或压力，再列各级别线段、圈数、DIF 比较、V 反条件和确认时间。2 日、1 日可为单圈。长级别自身的反向单间背离会否定顺势回轴交易。内层第一圈须在推动级别前一圈回轴后开始。次四升级与 V 反分开记录。遇到新口述规则，在说明中记录差异，代码同时更新 Momentum.pine 和 scripts/momentum.py。

在 BTC 和 NQ 上以 2022 年为起点，按实际可用数据分档。运行 python scripts/replay_momentum.py、python scripts/check_markups.py 及 python -m unittest discover -s tests -p test_momentum.py。需要更新行情时先运行 python scripts/momentum_data.py。用 node tests/check_momentum.cjs BTC_15m 15 核对开平仓。区分成交、拦截和静态图例。禁止把标注日期、点位、品种特例写入交易判断。

复核 2026 年 5 月的反例时，打开 output/momentum/review.html 的 BTC_15m 拦截复盘，检查 4 日、2 日、1 日、16 小时、12 小时及 6 小时。明确哪些级别只提供背景，哪些证据实际改变了交易。
