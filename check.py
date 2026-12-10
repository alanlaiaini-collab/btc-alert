import os
import requests

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
SYMBOL = "BTCUSDT"
INTERVAL = "5m"
STREAK = 4
URL = "https://data-api.binance.vision/api/v3/klines"


def send(text):
    requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": text},
        timeout=10,
    )


r = requests.get(
    URL,
    params={"symbol": SYMBOL, "interval": INTERVAL, "limit": 30},
    timeout=10,
)
r.raise_for_status()
candles = [(float(c[1]), float(c[4])) for c in r.json()[:-1]]

direction, length = None, 0
for o, c in reversed(candles):
    d = "UP" if c > o else "DOWN" if c < o else None
    if d is None:
        break
    if direction is None:
        direction = d
    if d != direction:
        break
    length += 1

price = candles[-1][1]
color = "GREEN" if direction == "UP" else "RED"
print("streak:", length, color, "price:", price)

if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
    send(f"Test OK. Current streak: {length} {color}. BTC: {price:,.2f}")
elif length == STREAK:
    send(f"{SYMBOL} {INTERVAL}: {STREAK} consecutive {color} candles. Last close: {price:,.2f}")
