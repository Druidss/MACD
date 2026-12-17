"""Generate standalone charts and ledgers. Run momentum_data.py first."""

import argparse
import csv
import gzip
import itertools
import json
from bisect import bisect_right
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean

from momentum import MIN, Config, Engine

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = ROOT / "output/momentum"
DATA = OUT / "data"
DOC = ROOT / "docs/momentum"
START = int(datetime(2022, 1, 1, tzinfo=UTC).timestamp() * 1000)
SERIES = [
    ("BTC_15m", 15),
    ("NQ_hist_15m", 15),
    ("NQ_recent_15m", 15),
    ("NQ_15m", 15),
    ("BTC_1H", 60),
    ("NQ_full_1H", 60),
    ("BTC_4H", 240),
    ("NQ_full_4H", 240),
    ("NQ_5m", 5),
    ("NQ_1m", 1),
]


def utc(t):
    return datetime.fromtimestamp(t / 1000, UTC).strftime("%Y-%m-%d %H:%M") if t else ""


def period(ms):
    minutes = ms // MIN
    return f"{minutes // 60}h" if minutes % 60 == 0 else f"{minutes}m"


def load(name, step):
    source = name if name != "BTC_4H" else "BTC_1H"
    with gzip.open(DATA / (source + ".json.gz")) as f:
        rows = json.load(f)
    if name == "BTC_4H":
        # Only complete, UTC-aligned blocks.
        rows = [
            [
                t,
                o,
                max(b[2] for b in rows[i : i + 4]),
                min(b[3] for b in rows[i : i + 4]),
                rows[i + 3][4],
                sum(b[5] for b in rows[i : i + 4]),
            ]
            for i, (t, o, *_) in enumerate(rows)
            if t % step == 0 and i + 3 < len(rows) and rows[i + 3][0] - t == 180 * MIN
        ]
    if (
        not rows
        or rows[0][0] < START
        or any(a[0] >= b[0] for a, b in itertools.pairwise(rows))
    ):
        raise ValueError(f"Check bounds or ordering for {name}")
    return rows


def chart(level, role, trade, ev=None):
    rows = level.bars

    def locate(stamp):
        return bisect_right(rows, stamp, key=lambda x: x[0]) - 1

    i = locate(trade["entry"])
    end = min(
        len(rows), max(i + 12, locate(trade.get("exit", trade["entry"])) + 8), i + 105
    )
    start = max(0, end - 180)
    marks = []

    def mark(stamp, label, price):
        idx = locate(stamp)
        if start <= idx < end and 0 <= stamp - rows[idx][0] < level.span:
            marks.append([idx - start, label, price])

    if ev:
        mark(ev.first.at, "U1", ev.first.price)
        mark(ev.second.at, "U2", ev.second.price)
    mark(trade["entry"], "拦截" if trade.get("blocked") else "开", trade["buy"])
    if "exit" in trade:
        mark(trade["exit"], "平", trade["sell"])
    return {
        "name": role + " " + period(level.span),
        "marks": marks,
        "bars": [[utc(r[0]), *[round(x, 5) for x in r[1:]]] for r in rows[start:end]],
    }


def report(e, q):
    b, m, z = e.base, e.by_n[q["middle"]], e.long
    f = e.by_n[q["n"]]
    driver = "次四升级" if m is e.fourth else "次三"
    v = {k: q[k] for k in ("side", "buy", "stop", "zero", "reason")}
    v.update(
        signal=utc(q["signal"]),
        entry=utc(q["entry"]),
        exit=utc(q.get("exit")),
        sell=q.get("sell"),
        pct=None,
        path=driver + " · " + " → ".join(period(x.span) for x in (z, m, f)),
    )
    if "exit" in q:
        v["pct"] = round((q["sell"] / q["buy"] - 1) * 100 * q["side"], 5)
    v["charts"] = [
        chart(b, "执行", q),
        chart(f, "内层", q, q["inner"]),
        chart(m, driver, q, q["mid"]),
        chart(z, "长级别", q),
    ]
    v["evidence"] = [
        f"长级别离轴始于 {utc(q['origin'])}。信号时 DEA {q['dea']:.3f}，归零带 ±{q['width']:.3f}。"
    ]
    if m is e.fourth:
        v["evidence"][0] += (
            f" 次四同段归轴 {q['returns']} 次，分立跳空 {q['gaps']} 次。"
        )
    for role, ev in [("中层", q["mid"]), ("内层", q["inner"])]:
        u, w = ev.first, ev.second
        v["evidence"].append(
            f"{role} U1 起于 {utc(u.start)}，{utc(ev.reset)} 回轴，U2 起于 {utc(w.start)}。"
            f"价格 {u.price:g} → {w.price:g}，DIF 绝对极值 {u.power:.3f} → {w.power:.3f}。"
            f"确认于 {utc(ev.confirmed)}。"
        )
    return v


def blocked_report(e, q):
    p = lambda n: period(n * e.step)
    trade = {"entry": q["stamp"], "buy": q["price"], "blocked": True}
    evidence = []
    reason = []
    charts = []
    for kind, n, ev, vt in q["reasons"]:
        reason.append(p(n) + kind)
        if kind.endswith("候选"):
            evidence.append(f"{p(n)} 于 {utc(vt)} 出现 DEA 近轴和多次分立跳空。")
        elif kind.endswith("V反"):
            evidence.append(f"{p(n)} 于 {utc(vt)} 两次归轴后反向放量突破均线。")
        else:
            evidence.append(
                f"{p(n)} {utc(ev.confirmed)} 确认{'顶' if ev.side < 0 else '底'}背离。价格 {ev.first.price:g} → {ev.second.price:g}，DIF 幅度 {ev.first.power:.2f} → {ev.second.power:.2f}。"
            )
        charts.append(chart(e.by_n[n], kind, trade, ev if "V反" not in kind else None))
    for n, seg, total, running, ev, v, dea, width in q["states"]:
        desc = (
            f"{p(n)} · {'水上' if seg > 0 else '水下'}段，已回轴 {total} 圈"
            + ("，新一圈进行中" if running else "")
            + f"，DEA {dea:.2f}，带宽 ±{width:.2f}"
        )
        if ev:
            desc += "，顶背离" if ev.side == -1 else "，底背离"
        if v:
            desc += "，V 反向上" if v > 0 else "，V 反向下"
        evidence.append(desc)
        if not any(n == item[1] for item in q["reasons"]):
            charts.append(chart(e.by_n[n], "环境", trade, ev))
    charts.extend(
        [
            chart(e.by_n[q["middle"]], "中层", trade, q["mid"]),
            chart(e.by_n[q["n"]], "内层", trade, q["inner"]),
        ]
    )
    return {
        "blocked": True,
        "signal": utc(q["signal"]),
        "entry": utc(q["signal"]),
        "buy": q["price"],
        "side": q["side"],
        "exit": "",
        "sell": None,
        "pct": None,
        "stop": None,
        "reason": "、".join(reason),
        "path": " → ".join(p(n) for n in (e.long.n, q["middle"], q["n"])),
        "zero": {1: "上级支撑", -1: "上级压力", 0: "上级未归轴"}[q["zone"]],
        "evidence": evidence,
        "charts": charts,
    }


def figma_cases():
    # Dates in board titles are only review windows and never supplied to Engine.
    pages = json.loads((DOC / "figma.json").read_text(encoding="utf8"))["pages"]
    frames = next(p["frames"] for p in pages if p["page"] == "2144:134")
    cases = []
    for num, date in [
        ("152", "01-05"),
        ("174", "01-12"),
        ("276", "02-22"),
        ("346", "03-16"),
        ("367", "03-23"),
        ("409", "04-06"),
        ("515", "05-04"),
        ("535", "05-11"),
        ("557", "05-18"),
    ]:
        frame = frames["2144:" + num]
        side = 1 if "买点" in frame["text"].values() else -1
        t = int(
            datetime.fromisoformat("2026-" + date + "T00:00:00+00:00").timestamp()
            * 1000
        )
        cases.append((num, date, side, t))
    return cases


def simulate(rows, step, cfg, cases=()):
    e = Engine(cfg, step)
    phases = {num: [0, 0, 0, 0] for num, *_ in cases}
    for i, row in enumerate(rows):
        # Some early-close NQ sessions contain a 30-minute final hourly bar.
        duration = min(step, rows[i + 1][0] - row[0]) if i + 1 < len(rows) else step
        e.update(row, duration)
        if cases and row[0] >= cases[0][3]:
            for num, _, side, t in cases:
                if t <= row[0] < t + 7 * 1440 * MIN and e.long.zone == side:
                    levels = phases[num]
                    for j in range(e.stage):
                        levels[j] += 1
                    if isinstance(e.pending, dict) and e.pending["side"] == side:
                        levels[3] += 1
    return e, phases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--middle", type=int, default=8)
    parser.add_argument("--ratio", type=int, default=8)
    parser.add_argument("--inner2", type=int, default=2)
    parser.add_argument("--inner1", type=int, default=1)
    parser.add_argument("--no-upgrade", action="store_false", dest="upgrade")
    parser.add_argument("--environment", type=int, default=6)
    parser.add_argument("--no-v", action="store_false", dest="use_v")
    parser.add_argument("--returns", type=int, default=2)
    parser.add_argument("--gaps", type=int, default=2)
    parser.add_argument("--ema-filter", action="store_true")
    parser.add_argument("--band", type=float, default=0.25)
    parser.add_argument("--widening", type=float, default=0.12)
    parser.add_argument("--weak", type=float, default=2.5)
    parser.add_argument("--lifetime", type=float, default=1.0)
    args = vars(parser.parse_args())
    args["require_ema"] = args.pop("ema_filter")
    OUT.mkdir(parents=True, exist_ok=True)
    groups, checks, ledger, stats = [], {}, [], []
    cases = figma_cases()
    audit, blocked = [], []
    for name, minutes in SERIES:
        step = minutes * MIN
        rows = load(name, step)
        cfg = Config(**args)
        e, phases = simulate(rows, step, cfg, cases if name == "BTC_15m" else ())
        key = name
        checks[key] = []
        tr = []
        for q in e.trades:
            trade = report(e, q)
            tr.append(trade)
            ledger.append(
                [
                    key,
                    trade["path"],
                    trade["zero"],
                    "多" if q["side"] == 1 else "空",
                    trade["signal"],
                    trade["entry"],
                    q["buy"],
                    q["stop"],
                    trade["exit"],
                    trade["sell"],
                    trade["pct"],
                    q["reason"],
                    *trade["evidence"],
                ]
            )
            checks[key].append([q["entry"], q["side"]])
            if "exit" in q:
                checks[key].append([q["exit"], 0])
        start, end = utc(rows[0][0]), utc(rows[-1][0])
        groups.append({"name": name + " · DIF", "from": start, "to": end, "trades": tr})
        rejected = [blocked_report(e, q) for q in e.rejected.values()]
        if rejected:
            groups.append(
                {
                    "name": name + " · 拦截复盘",
                    "from": start,
                    "to": end,
                    "trades": rejected,
                }
            )
            for v in rejected:
                blocked.append(
                    [
                        name,
                        v["signal"],
                        "多" if v["side"] > 0 else "空",
                        v["path"],
                        v["reason"],
                        " ".join(v["evidence"]),
                    ]
                )
        closed = [v["pct"] for v in tr if v["pct"] is not None]
        win = (
            f"{100 * sum(x > 0 for x in closed) / len(closed):.1f}%" if closed else "—"
        )
        avg = f"{mean(closed):+.3f}%" if closed else "—"
        upgrades = sum(q["middle"] == e.fourth.n for q in e.trades)
        stats.append(
            f"| {name} | {e.promotions} / {upgrades} | {start[:10]} 至 {end[:10]} | {len(rows)} | "
            f"{' / '.join(map(str, e.counts[:3]))} | {len(tr)} / {len(closed)} | {win} | {avg} |"
        )
        print(stats[-1], flush=True)
        if phases:
            for num, date, side, t in cases:
                counts = " / ".join(map(str, phases[num]))
                audit.append(
                    f"| [{date}](https://www.figma.com/design/1FpPFKNgde0fI8VVL9wXvl/ss2026?node-id=2144-{num}) | "
                    f"{'买' if side > 0 else '卖'} | DIF | {counts} |"
                )
        del e
    with (OUT / "trades.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "样本",
                "路径",
                "归轴",
                "方向",
                "确认UTC",
                "开仓UTC",
                "开仓价",
                "失效价",
                "平仓UTC",
                "平仓价",
                "方向收益%",
                "原因",
                "长级别",
                "中层",
                "内层",
            ]
        )
        w.writerows(ledger)
    with (OUT / "blocked.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["样本", "信号UTC", "方向", "路径", "拦截条件", "各层证据"])
        w.writerows(blocked)
    (OUT / "checks.json").write_text(json.dumps(checks, indent=2), encoding="utf8")
    template = (HERE / "momentum_review.html").read_text(encoding="utf8")
    payload = json.dumps(
        groups, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).replace("<", r"\u003c")
    (OUT / "review.html").write_text(
        template.replace("__DATA__", payload), encoding="utf8"
    )
    summary = f"""# 嵌套背离回测

[离线逐笔图](review.html) · [模拟交割单](trades.csv) · [规则](../../docs/momentum/README.md) · [行情来源](../../docs/momentum/data.md)

[拦截记录](blocked.csv) · [画板和作业复核](markups.md)。上级环境为长级别 × {cfg.environment}。本级反向单间背离、上级归轴伴随反向内部单间或 V 反均拦截。V 反过滤{"开启" if cfg.use_v else "关闭"}。同一中层同一轮只记录首次拦截，未成交的候选独立展示。

交易信号按收盘确认，下一根可用 K 线开盘成交。区间为原始 K 线起始时间，UTC。每组从首根独立预热，长级别满 {cfg.slow} 根后才可交易。

图表倍数为长 {cfg.middle * cfg.ratio} → 中 {cfg.middle} → 内 {cfg.inner1} 或 {cfg.inner2}。次四升级{"开启" if cfg.upgrade else "关闭"}，同段至少 {cfg.returns} 次归轴、{cfg.gaps} 次分立跳空。达标按首次取得资格计，升级成交已包含在总开仓中。所有单间背离只比较 DIF。归轴系数 {cfg.band}，增宽 {cfg.widening}，弱穿上限 {cfg.weak}，有效期 {cfg.lifetime}，辅助均线过滤{"开启" if cfg.require_ema else "关闭"}。

| 数据组 | 次四达标 / 升级成交 | UTC 区间 | K 线 | 归轴 / 加中层 / 再加内层 | 开仓 / 平仓 | 胜率 | 单笔均值 |
|---|---|---|---:|---:|---:|---:|---:|
{chr(10).join(stats)}

三层条件统计的是满足条件的执行 K 线数，同一次归轴可能持续多根。胜率、单笔均值只用已平仓交易。按方向计算标的价格变动，未扣成本、滑点、融资或换月费用，不代表账户收益。BTC 空头为假设性信号。零交易保留。不同组存在重叠，尤其 NQ 历史与近期 15 分钟数据，不能相加。NQ_full_4H 覆盖自 2022 年首个交易时段起的日期范围，存在休市与缺口。15 分钟样本分来源独立运行。

## Figma 标注窗口核查

BTC 15 分钟图。取 2026 年画板标题日期起 7 个 UTC 日，同一画板重复买卖标签合并。只检查同向条件与发单，不把同周信号当作命中。KW1 无明确起日，另见索引。手绘周期可与本组不同。

| 起日与画板 | 方向 | 口径 | 归轴 / 加中层 / 加内层 / 发单 |
|---|---|---|---:|
{chr(10).join(audit)}
"""
    (OUT / "README.md").write_text(summary, encoding="utf8")


if __name__ == "__main__":
    main()
