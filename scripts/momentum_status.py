"""Print the open and pending momentum orders from the generated review.

Run scripts/dynamic_review.py first to refresh market data and the report.
"""
import json
from datetime import UTC, datetime
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "output/momentum/review.html"


def fmt(minutes):
    return datetime.fromtimestamp(minutes * 60, UTC).strftime("%Y-%m-%d %H:%M")


def main():
    data, _ = json.JSONDecoder().raw_decode(OUT.read_text("utf-8").split("const D = ", 1)[1])
    cards = data["cards"]
    print(f"数据截至 {data['meta']['generated']} UTC（收盘确认，下一小时开盘成交）")
    for market in sorted({c["market"] for c in cards}):
        print(f"\n== {market}")
        live = [c for c in cards if c["market"] == market and (c["open"] or c["exit_kind"] == "pending")]
        if not any(c["kind"] != 3 for c in live):
            last = [c for c in cards if c["market"] == market and c["kind"] != 3][-1]
            print(f"核心单空仓。上一笔 #{last['id']}（{last['entry_line'][:16]} UTC）{last['side']} · {last['exit_line']}")
        for c in live:
            print(f"#{c['id']} {c['form']} · 做{c['side']} · {c['path']} · 管理级别 {c['management']}")
            print(f"  入场：{c['entry_line']}")
            print(f"  状态：{c['exit_line']} · {c['pct']:+.2f}%")
            print(f"  止损：{c['invalid_rule']}")
            print(f"  离场：{c['exit_rule']}")
            for r in c["rolls"]:
                print(f"  止损移动：{fmt(r['t'])} {r['path']} {r['before']} → {r['stop']}")
            for x in c["inside"][-5:]:
                print(f"  仓内观察：{fmt(x['t'])} {x['side']} {x['path']} — {x['why']}")
        for b in [b for b in data["blocked"] if b["market"] == market][-3:]:
            print(f"未进场：{b['signal']} {b['side']} {b['path']} — {b['why']}")


if __name__ == "__main__":
    main()
