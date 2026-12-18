import csv
import os
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone

import requests

# Historical research only. This script does not connect to or modify the live bot.
SYMBOL = "BTCUSDT"
URL = "https://data-api.binance.vision/api/v3/klines"
INTERVAL = "5m"
STEP_MS = 5 * 60 * 1000
YEARS = [2020, 2021, 2022, 2023]

# Match the earlier historical comparison assumptions:
# A $1 winning contract bought at $0.53 pays $1 gross.
ENTRY_PRICE = 0.53
STARTING_BANKROLL = 800.0

STRATEGIES = [
    {
        "name": "Original",
        "trigger": 5,
        "confirmations": 0,
        "stakes": [1, 10, 20, 20],
    },
    {
        "name": "V5",
        "trigger": 5,
        "confirmations": 0,
        "stakes": [1, 10, 27, 13],
    },
    {
        "name": "V8",
        "trigger": 5,
        "confirmations": 1,
        "stakes": [5, 15, 30],
    },
]


def utc_ms(year, month=1, day=1):
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp() * 1000)


def fetch_year(year):
    start = utc_ms(year)
