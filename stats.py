import csv
import os
import time
from collections import Counter
from datetime import datetime, timezone

import requests

SYMBOL = "BTCUSDT"
INTERVAL = "5m"
URL = "https://data-api.binance.vision/api/v3/klines"
START = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
STEP = 5 * 60 * 1000

rows = []
start = START
now_ms = int(time.time() * 1000)
while start < now_ms:
    r = requests.get(
        URL,
        params={"symbol": SYMBOL, "interval": INTERVAL,
                "startTime": start, "limit": 1000},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    if not data:
        break
    rows.extend(data)
    start = data[-1][0] + STEP
    time.sleep(0.2)

rows = [c for c in rows if c[6] < now_ms]  # closed candles only

with open("btc_5m_2026.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["open_time_utc", "open", "high", "low", "close", "volume"])
    for c in rows:
        t = datetime.fromtimestamp(c[0] / 1000, tz=timezone.utc)
        w.writerow([t.strftime("%Y-%m-%d %H:%M"), c[1], c[2], c[3], c[4], c[5]])

ups, downs = Counter(), Counter()
cur_dir, cur_len = None, 0


def flush():
    if cur_dir == "UP":
        ups[cur_len] += 1
    elif cur_dir == "DOWN":
        downs[cur_len] += 1


for c in rows:
    o, cl = float(c[1]), float(c[4])
    d = "UP" if cl > o else "DOWN" if cl < o else None
    if d is not None and d == cur_dir:
        cur_len += 1
    else:
        flush()
        cur_dir, cur_len = d, (1 if d else 0)
flush()


def reached(counter, n):
    return sum(v for k, v in counter.items() if k >= n)


def cont(counter, n):
    r = reached(counter, n)
    return f"{reached(counter, n + 1) / r * 100:.0f}%" if r else "-"


first = datetime.fromtimestamp(rows[0][0] / 1000, tz=timezone.utc)
last = datetime.fromtimestamp(rows[-1][0] / 1000, tz=timezone.utc)
max_len = max(list(ups) + list(downs))

lines = [
    f"## {SYMBOL} {INTERVAL} streaks",
    f"{len(rows):,} candles, {first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M} UTC",
    "",
    "| Length | UP streaks | DOWN streaks | UP went on | DOWN went on |",
    "|---|---|---|---|---|",
]
for n in range(3, max_len + 1):
    lines.append(f"| {n} | {ups[n]} | {downs[n]} | {cont(ups, n)} | {cont(downs, n)} |")

out = "\n".join(lines)
print(out)
path = os.environ.get("GITHUB_STEP_SUMMARY")
if path:
    with open(path, "a") as f:
        f.write(out + "\n")
