---
name: momentum-review
description: 在 MACD 项目复核 BTC、NQ 的动能交易系统。涉及动态主级别归零轴、单间背离级别、嵌套背离、次四与 V 反、离场与反向传递时使用。
---

从仓库根目录读取 docs/momentum/README.md，再按需读 book.md、homework.md、markups.md、figma.json 和 data.md。用 docs/momentum/sources.md 区分原始资料、本人更正和模型假设。

级别是动态判断的，不写死倍数。先找 12h 及以上正在归零轴的主级别，说明它是水下回升的压力还是水上回落的支撑。再依次排查主级别的次1、次2、次3，找出最先成立同向单间（只比较 DIF）的级别，然后在该级别 U2 内部查它自己的次1、次2、次3 是否嵌套单间。逐级列出线段、圈数、DIF 比较和确认时间，次四与 V 反分开记录。

只有两种操作形态：主级别第一次归零轴的反抽，以及反抽后内部反向单间加嵌套推动的再次归零轴和穿零轴。离场时按主级别第一代级别由小到大寻找反向单间及嵌套，并说明它如何向更长级别传递。主级别自身的反向单间否定顺势交易。内层第一圈须在单间级别前一圈回轴之后开始。

需要行情时运行 python scripts/momentum_data.py。复盘单子写在 scripts/dynamic_review.py 的 REVIEW 列表里，运行 python scripts/dynamic_review.py 生成 output/momentum/review.html。遇到新口述规则先记入 docs/momentum/README.md。禁止把画板日期、点位和品种特例写入交易判断。