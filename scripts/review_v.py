"""Report overlapping V conditions separately from order generation."""

import argparse
import csv

from momentum import MIN, Config, Level
from replay_momentum import OUT, SERIES, load, utc


def overlaps(rows, step, small, large):
    levels = [Level(Config(), n, step) for n in (small, large)]
    previous = 0
    for row in rows:
        for x in levels:
            x.feed(row, step)
        a, b = levels
        direction = a.v_side or a.possible
        both = direction if direction == (b.v_side or b.possible) else 0
        if both and both != previous:
            evidence = []
            for x in levels:
                evidence.extend(
                    [
                        "启动" if x.v_side else "候选",
                        utc(x.v_time if x.v_side else x.possible_at),
                        round(x.dea, 4),
                        round(x.dif, 4),
                    ]
                )
            yield [utc(row[0] + step), "向上" if both > 0 else "向下", *evidence]
        previous = both


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--small", type=int, default=2)
    parser.add_argument("--ratio", type=int, default=3)
    p = parser.parse_args()
    if p.small < 1 or p.ratio < 2:
        parser.error("Invalid observation levels")
    with (OUT / "v.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "档案",
                "小级别分钟",
                "大级别分钟",
                "重合时间UTC",
                "方向",
                "小级别状态",
                "开始UTC",
                "小DEA",
                "小DIF",
                "大级别状态",
                "开始UTC",
                "大DEA",
                "大DIF",
            ]
        )
        for name, minutes in SERIES:
            if minutes != 15:
                continue
            step = minutes * MIN
            large = p.small * p.ratio
            rows = load(name, step)
            pairs = list(overlaps(rows, step, p.small, large))
            print(name, len(pairs))
            writer.writerows(
                [name, minutes * p.small, minutes * large, *row] for row in pairs
            )
