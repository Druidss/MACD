"""Source-specific review windows. Labels here never feed the trading model."""

import gzip
import json
from datetime import UTC, datetime

from momentum import MIN, Config
from momentum_data import binance, fold
from replay_momentum import DATA, OUT, figma_cases, load, simulate, utc

DAY = 1440 * MIN


def sample3():
    path = DATA / "BTC_oct23_3m.json.gz"
    if not path.exists():
        start = int(datetime(2023, 9, 10, tzinfo=UTC).timestamp() * 1000)
        end = int(datetime(2023, 10, 6, tzinfo=UTC).timestamp() * 1000)
        raw = list(binance("1m", start, end))
        assert [x[0] for x in raw] == list(range(start, end, MIN))
        rows = [fold(raw[i : i + 3], raw[i][0]) for i in range(0, len(raw), 3)]
        with gzip.open(path, "wt") as f:
            json.dump(rows, f)
    with gzip.open(path) as f:
        return json.load(f)


def main():
    cases = {num: (date, side, t) for num, date, side, t in figma_cases()}
    for key, date, side in [
        ("作业 A", "2023-10-04", 1),
        ("作业 B", "2026-03-19", -1),
        ("作业 C", "2026-05-19", -1),
    ]:
        cases[key] = (
            date,
            side,
            int(datetime.fromisoformat(date + "T00:00:00+00:00").timestamp() * 1000),
        )
    # key, chart in minutes, middle bars, long/middle, inner multiples, review comment.
    paths = [
        ("152", 15, 4, 6, 1, 2, "图表和标题 6h，正文写 12h，内层为推测"),
        ("152", 15, 4, 12, 1, 2, "同图用正文 12h 复核"),
        ("174", 60, 8, 6, 1, 2, "2 日压力，8h 反弹，1h 击破"),
        ("276", 15, 24, 4, 2, 6, "假定日线为长级别，原注明写 30m 非背离"),
        ("346", 15, 24, 4, 3, 6, "日线内部 6h U2，内层为推测"),
        ("367", 15, 4, 6, 1, 2, "6h 压制，原注 1h 走底，非标准套顶"),
        ("409", 60, 24, 4, 3, 6, "日线与 6h 走底，假定长级别 4 日"),
        ("515", 60, 16, 6, 2, 4, "正文 4 日，16h 内 4h"),
        ("535", 60, 16, 6, 2, 4, "4 日压力下 16h 与 4h"),
        ("557", 60, 24, 4, 3, 6, "4 日压力，日线失守，3h 反抽"),
        ("作业 A", 3, 5, 10, 1, 2, "第二周第 1 次第 5 页，按实图 3m"),
        ("作业 B", 60, 8, 3, 1, 2, "走顶走底第 2 页，日线 → 8h → 2h"),
        ("作业 C", 60, 12, 8, 1, 4, "走顶走底第 3 页，4 日 → 12h → 4h，另看 1h"),
    ]
    sources = {
        15: load("BTC_15m", 15 * MIN),
        60: load("BTC_1H", 60 * MIN),
        3: sample3(),
    }
    lines = [
        "# 手工标注与模型逐层对照",
        "",
        "买卖方向来自 Figma 文本或作业。按标注日期，Figma 检查七个 UTC 日，作业检查一个 UTC 日。表中为同向执行 K 线数。末列只列同方向模拟开仓，未对准到单根 K 线。空白时间段不作反例。",
        "",
        "级别以分钟列出，顺序为长 → 中 → 两个内层候选。保留次四替代规则。部分画板没有写明三个级别，以下为近似复核。没有按结果调参。使用 BTCUSDT，作业原图 BTCUSD，时区未统一。",
        "",
        "| 日期 | 画板或作业 | 方向 | 级别（分） | 归轴 / 加中层 / 加内层 | 同向开仓 UTC | 读图依据 |",
        "|---|---|---|---|---:|---|---|",
    ]
    for key, step, mid, ratio, a, b, note in paths:
        date, side, t = cases[key]
        end = t + (DAY if key.startswith("作业") else 7 * DAY)
        rows = [r for r in sources[step] if r[0] < end]
        cfg = Config(middle=mid, ratio=ratio, inner1=a, inner2=b)
        e, phases = simulate(rows, step * MIN, cfg, [(key, date, side, t)])
        counts = " / ".join(map(str, phases[key][:3]))
        hits = ", ".join(
            utc(v["entry"])
            for v in e.trades
            if v["side"] == side and t <= v["entry"] < end
        )
        opposite = [
            utc(v["entry"])
            for v in e.trades
            if v["side"] == -side and t <= v["entry"] < end
        ]
        if opposite:
            note += "。反向开仓 " + ", ".join(opposite)
        link = (
            f"[{key}](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-{key})"
            if key.isdigit()
            else key
        )
        levels = f"{step * mid * ratio} → {step * mid} → {step * a} / {step * b}"
        lines.append(
            f"| {date if '-' in date[4:] else '2026-' + date} | {link} | {'买' if side > 0 else '卖'} | {levels} | {counts} | {hits or '—'} | {note} |"
        )
        del e
    lines += [
        "",
        "作业 A 另用 Binance 2023-09-10 至 10-05 的 1m 聚合为 3m。其余组从 2022 年初预热。所有窗口仅用于复核，日期、方向与点位不进入信号。",
    ]
    (OUT / "markups.md").write_text("\n".join(lines) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
