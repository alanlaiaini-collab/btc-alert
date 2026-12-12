import csv
import os
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

import requests

SYMBOL = "BTCUSDT"
URL = "https://data-api.binance.vision/api/v3/klines"
STEP = 5 * 60 * 1000
TRIGGER = 4  # 4 same-colour candles in a row, first bet on the 5th
STAKES = [1, 3.3, 11, 36, 118]
PAYOUTS = [1.82, 1.88, 1.90, 1.92, 1.96]
YEARS = [2024, 2025]


def fetch(year):
    start = int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    end = int(datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    rows = []
    while start < end:
        r = requests.get(
            URL,
            params={"symbol": SYMBOL, "interval": "5m", "startTime": start,
                    "endTime": end - 1, "limit": 1000},
            timeout=30,
        )
        r.raise_for_status()
        data = r.json()
        if not data:
            break
        rows.extend(data)
        start = data[-1][0] + STEP
        time.sleep(0.2)
    return rows


def save_csv(rows, year):
    with open(f"btc_5m_{year}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["open_time_utc", "open", "high", "low", "close", "volume"])
        for c in rows:
            t = datetime.fromtimestamp(c[0] / 1000, tz=timezone.utc)
            w.writerow([t.strftime("%Y-%m-%d %H:%M"), c[1], c[2], c[3], c[4], c[5]])


def simulate(rows):
    n = len(rows)
    d = []
    for c in rows:
        o, cl = float(c[1]), float(c[4])
        d.append(1 if cl > o else -1 if cl < o else 0)
    run = [0] * n
    for i in range(n):
        if d[i] == 0:
            run[i] = 0
        elif i > 0 and d[i] == d[i - 1]:
            run[i] = run[i - 1] + 1
        else:
            run[i] = 1
    seqs = []
    i = 0
    K = len(STAKES)
    while i < n:
        if run[i] == TRIGGER:
            D = d[i]
            res, W, L = None, 0.0, 0.0
            for k, s in enumerate(STAKES):
                j = i + 1 + k
                if j >= n:
                    res = "open"
                    break
                if d[j] == -D:
                    W, res = s, k + 1
                    break
                L += s
            if res is None:
                res = "bust"
            if res == "open":
                break
            month = datetime.fromtimestamp(rows[i][0] / 1000, tz=timezone.utc).month
            seqs.append((month, res, W, L))
            i += 1 + (K if res == "bust" else res)
        else:
            i += 1
    return seqs


def money(seqs, p):
    cum = peak = drop = need = 0.0
    months = defaultdict(float)
    for month, res, W, L in seqs:
        nb = len(STAKES) if res == "bust" else res
        cs = 0.0
        for k in range(nb):
            cs += STAKES[k]
            need = max(need, cs - cum)
        pnl = p * W - L
        cum += pnl
        months[month] += pnl
        peak = max(peak, cum)
        drop = max(drop, peak - cum)
    good = sum(1 for v in months.values() if v > 0)
    return cum, drop, need, good, len(months)


def report(rows, year):
    seqs = simulate(rows)
    c = Counter(s[1] for s in seqs)
    busts = c.get("bust", 0)
    W = sum(s[2] for s in seqs)
    L = sum(s[3] for s in seqs)
    days = len(rows) / 288
    out = [f"## {year}: {len(rows):,} candles",
           f"Signals: {len(seqs):,} (about {len(seqs) / days:.1f} a day)",
           "Wins by bet: " + ", ".join(f"#{k} {c.get(k, 0)}" for k in range(1, 6)),
           f"Lost all five: {busts} (about one every {days / max(busts, 1):.1f} days)",
           f"Break-even payout: {1 + L / W:.3f}",
           "",
           "| Payout | Net | Worst drop | Money needed | Good months |",
           "|---|---|---|---|---|"]
    reach = len(seqs)
    rates = []
    for k in range(1, 6):
        w = c.get(k, 0)
        rates.append(f"#{k} {w / reach * 100:.0f}%" if reach else f"#{k} -")
        reach -= w
    for p in PAYOUTS:
        net, drop, need, good, m = money(seqs, p - 1)
        out.append(f"| {p:.2f} | {net:+,.0f} | {drop:,.0f} | {need:,.0f} | {good}/{m} |")
    out.append("")
    out.append("Win rate of each bet (of those placed): " + ", ".join(rates))
    out.append("")
    return "\n".join(out)


def main():
    text = f"# 4 in a row, first bet on the 5th, ladder {STAKES}\n\n"
    for year in YEARS:
        rows = fetch(year)
        save_csv(rows, year)
        text += report(rows, year) + "\n"
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a") as f:
            f.write(text)


if __name__ == "__main__":
    main()
