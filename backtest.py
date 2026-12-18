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
    end = utc_ms(year + 1)
    rows = []

    while start < end:
        response = requests.get(
            URL,
            params={
                "symbol": SYMBOL,
                "interval": INTERVAL,
                "startTime": start,
                "endTime": end - 1,
                "limit": 1000,
            },
            timeout=30,
        )
        response.raise_for_status()
        batch = response.json()

        if not batch:
            break

        rows.extend(batch)
        next_start = int(batch[-1][0]) + STEP_MS
        if next_start <= start:
            raise RuntimeError(f"Binance pagination did not advance for {year}.")
        start = next_start
        time.sleep(0.15)

    # Keep only the requested calendar year and sort by candle open time.
    rows = [r for r in rows if utc_ms(year) <= int(r[0]) < end]
    rows.sort(key=lambda r: int(r[0]))
    return rows


def save_year_csv(rows, year):
    filename = f"btc_5m_{year}.csv"
    with open(filename, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "open_time_utc", "open_time_ms", "open", "high",
            "low", "close", "volume"
        ])
        for candle in rows:
            timestamp = datetime.fromtimestamp(
                int(candle[0]) / 1000, tz=timezone.utc
            )
            writer.writerow([
                timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                int(candle[0]),
                candle[1], candle[2], candle[3], candle[4], candle[5]
            ])
    return filename


def candle_directions(rows):
    directions = []
    for candle in rows:
        opening = float(candle[1])
        closing = float(candle[4])
        if closing > opening:
            directions.append(1)
        elif closing < opening:
            directions.append(-1)
        else:
            directions.append(0)
    return directions


def simulate_strategy(rows, strategy):
    """
    Direction convention:
      +1 = bullish candle; -1 = bearish candle; 0 = flat candle.

    A signal is formed by `trigger` consecutive non-flat candles of one colour.
    The position is the opposite direction.
    Each stage is placed on the next available 5m candle.
    A same-direction candle loses the stage; an opposite candle wins it;
    a flat candle refunds that stage and advances to the next stage.

    V8 requires one additional same-colour confirmation candle and therefore
    starts its first bet on candle 7. After a completed ladder, the final
    ladder candle seeds the next streak, matching the agreed replay convention.
    """
    directions = candle_directions(rows)
    n = len(rows)
    trigger = strategy["trigger"]
    confirmations = strategy["confirmations"]
    stakes = strategy["stakes"]

    results = []
    stage_bets = []
    index = 0
    streak_direction = None
    streak_length = 0
    open_ladder = None
    underfunded_ladders = 0
    incomplete_ladders = 0
    signal_candidates = 0
    accepted_signals = 0
    confirmation_failures = 0

    cash = STARTING_BANKROLL

    while index < n:
        direction = directions[index]

        if direction == 0:
            streak_direction = None
            streak_length = 0
        elif direction == streak_direction:
            streak_length += 1
        else:
            streak_direction = direction
            streak_length = 1

        if streak_length != trigger:
            index += 1
            continue

        signal_index = index
        signal_direction = streak_direction
        signal_candidates += 1

        # Additional confirmation candles must continue in the signal direction.
        confirmation_ok = True
        for offset in range(1, confirmations + 1):
            confirmation_index = signal_index + offset
            if confirmation_index >= n:
                confirmation_ok = False
                open_ladder = {
                    "strategy": strategy["name"],
                    "signal_time": rows[signal_index][0],
                    "status": "incomplete_confirmation",
                }
                incomplete_ladders += 1
                index = n
                break
            if directions[confirmation_index] != signal_direction:
                confirmation_ok = False
                confirmation_failures += 1
                # Process the failed confirmation candle as the start of a new
                # streak on the next loop iteration.
                index = confirmation_index
                break

        if not confirmation_ok:
            if index >= n:
                break
            continue

        accepted_signals += 1
        entry_index = signal_index + confirmations + 1
        if entry_index >= n:
            open_ladder = {
                "strategy": strategy["name"],
                "signal_time": rows[signal_index][0],
                "status": "incomplete_no_entry_candle",
            }
            incomplete_ladders += 1
            break

        ladder_start_cash = cash
        ladder_net = 0.0
        winning_stage = None
        stage_outcomes = []
        last_used_index = entry_index - 1
        underfunded = False
        incomplete = False

        for stage_number, stake in enumerate(stakes, start=1):
            candle_index = entry_index + stage_number - 1

            if candle_index >= n:
                incomplete = True
                break

            if cash < stake:
                underfunded = True
                break

            candle_direction = directions[candle_index]
            if candle_direction == -signal_direction:
                outcome = "win"
                stage_net = stake * (1.0 / ENTRY_PRICE - 1.0)
                winning_stage = stage_number
            elif candle_direction == signal_direction:
                outcome = "loss"
                stage_net = -stake
            else:
                outcome = "flat_refund"
                stage_net = 0.0

            cash += stage_net
            ladder_net += stage_net
            last_used_index = candle_index

            stage_outcomes.append(outcome)
            stage_bets.append({
                "strategy": strategy["name"],
                "signal_time_utc": datetime.fromtimestamp(
                    rows[signal_index][0] / 1000, tz=timezone.utc
                ).isoformat(),
                "stage": stage_number,
                "stake_usdt": stake,
                "bet_time_utc": datetime.fromtimestamp(
                    rows[candle_index][0] / 1000, tz=timezone.utc
                ).isoformat(),
                "bet_direction": "UP" if signal_direction == -1 else "DOWN",
                "candle_result": (
                    "UP" if candle_direction == 1
                    else "DOWN" if candle_direction == -1
                    else "FLAT"
                ),
                "outcome": outcome,
                "net_pnl_usdt": round(stage_net, 8),
            })

            if outcome == "win":
                break

        if underfunded:
            underfunded_ladders += 1
            open_ladder = {
                "strategy": strategy["name"],
                "signal_time": rows[signal_index][0],
                "status": "insufficient_bankroll",
            }
            break

        if incomplete:
            incomplete_ladders += 1
            open_ladder = {
                "strategy": strategy["name"],
                "signal_time": rows[signal_index][0],
                "status": "incomplete_ladder_at_dataset_end",
            }
            # Do not include an unfinished ladder in realized PnL results.
            cash -= ladder_net
            break

        status = "win" if winning_stage is not None else "no_win"
        completion_time = rows[last_used_index][0]
        results.append({
            "strategy": strategy["name"],
            "signal_time_ms": int(rows[signal_index][0]),
            "signal_time_utc": datetime.fromtimestamp(
                rows[signal_index][0] / 1000, tz=timezone.utc
            ).isoformat(),
            "entry_time_utc": datetime.fromtimestamp(
                rows[entry_index][0] / 1000, tz=timezone.utc
            ).isoformat(),
            "completion_time_ms": int(completion_time),
            "completion_time_utc": datetime.fromtimestamp(
                completion_time / 1000, tz=timezone.utc
            ).isoformat(),
            "signal_direction": "UP" if signal_direction == 1 else "DOWN",
            "winning_stage": winning_stage or "",
            "status": status,
            "stages_placed": len(stage_outcomes),
            "flat_refunds": stage_outcomes.count("flat_refund"),
            "losses": stage_outcomes.count("loss"),
            "net_pnl_usdt": round(ladder_net, 8),
            "cash_after_ladder_usdt": round(cash, 8),
            "stage_outcomes": ";".join(stage_outcomes),
        })

        # The final candle used by the ladder seeds the next streak.
        final_direction = directions[last_used_index]
        if final_direction == 0:
            streak_direction = None
            streak_length = 0
        else:
            streak_direction = final_direction
            streak_length = 1
        index = last_used_index + 1

    return {
        "results": results,
        "stage_bets": stage_bets,
        "open_ladder": open_ladder,
        "underfunded_ladders": underfunded_ladders,
        "incomplete_ladders": incomplete_ladders,
        "signal_candidates": signal_candidates,
        "accepted_signals": accepted_signals,
        "confirmation_failures": confirmation_failures,
        "ending_cash": cash,
    }


def drawdown_and_recovery(results):
    cumulative = 0.0
    peak = 0.0
    peak_time = None
    max_drawdown = 0.0
    longest_recovery_days = 0.0
    current_drawdown_days = 0.0
    in_drawdown = False

    for result in results:
        cumulative += float(result["net_pnl_usdt"])
        timestamp = int(result["completion_time_ms"])

        if cumulative >= peak:
            if in_drawdown and peak_time is not None:
                recovered_days = (timestamp - peak_time) / 86400000
                longest_recovery_days = max(longest_recovery_days, recovered_days)
            peak = cumulative
            peak_time = timestamp
            in_drawdown = False
        else:
            in_drawdown = True
            max_drawdown = max(max_drawdown, peak - cumulative)

    if in_drawdown and peak_time is not None and results:
        current_drawdown_days = (
            int(results[-1]["completion_time_ms"]) - peak_time
        ) / 86400000

    return max_drawdown, longest_recovery_days, current_drawdown_days


def write_csv(filename, rows, fieldnames):
    with open(filename, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    yearly_rows = {}
    all_rows = []

    print("Downloading Binance BTCUSDT 5-minute candles for 2020-2023...")
    for year in YEARS:
        rows = fetch_year(year)
        if not rows:
            raise RuntimeError(f"No Binance candles returned for {year}.")
        yearly_rows[year] = rows
        all_rows.extend(rows)
        save_year_csv(rows, year)
        print(f"{year}: downloaded {len(rows):,} candles.")

    all_rows.sort(key=lambda row: int(row[0]))
    timestamps = [int(row[0]) for row in all_rows]

    duplicate_count = len(timestamps) - len(set(timestamps))
    if duplicate_count:
        raise RuntimeError(f"Data validation failed: {duplicate_count} duplicate candles.")

    gaps = []
    for previous, current in zip(timestamps, timestamps[1:]):
        if current - previous != STEP_MS:
            gaps.append((previous, current))

    if gaps:
        preview = gaps[:10]
        raise RuntimeError(
            f"Data validation failed: found {len(gaps)} missing-candle gaps. "
            f"First gaps (previous_ms, next_ms): {preview}. "
            "No strategy results were generated to avoid misleading comparisons."
        )

    expected_per_year = 365 * 24 * 12
    year_quality = []
    for year in YEARS:
        count = len(yearly_rows[year])
        expected = (366 if year % 4 == 0 else 365) * 24 * 12
        year_quality.append({
            "year": year,
            "candles": count,
            "expected_5m_candles": expected,
            "difference": count - expected,
            "first_open_utc": datetime.fromtimestamp(
                int(yearly_rows[year][0][0]) / 1000, tz=timezone.utc
            ).isoformat(),
            "last_open_utc": datetime.fromtimestamp(
                int(yearly_rows[year][-1][0]) / 1000, tz=timezone.utc
            ).isoformat(),
            "duplicates": 0,
            "gaps_in_combined_dataset": 0,
        })

    write_csv(
        "data_quality_2020_2023.csv",
        year_quality,
        list(year_quality[0].keys()),
    )

    all_trade_results = []
    all_stage_bets = []
    summary_rows = []
    annual_rows = []
    monthly_rows = []
    report_lines = [
        "# BTCUSDT 5-minute strategy comparison: 2020-2023",
        "",
        f"- Candles: {len(all_rows):,}",
        f"- Period: {datetime.fromtimestamp(timestamps[0]/1000, tz=timezone.utc).date()} "
        f"to {datetime.fromtimestamp(timestamps[-1]/1000, tz=timezone.utc).date()}",
        f"- Entry price assumption: ${ENTRY_PRICE:.2f}",
        f"- Starting bankroll per strategy: ${STARTING_BANKROLL:,.2f}",
        "- Flat candle: stake refunded; ladder advances to the next stage.",
        "- Same-direction candle: stage loses its stake.",
        "- Opposite-direction candle: stage wins and returns $1 per $0.53 contract.",
        "- No fees, slippage, live quote variation, or order rejections are modeled.",
        "",
        "## Strategy results",
        "",
        "| Strategy | Accepted signals | Signals/day | Completed ladders | Wins | No-win ladders | Net PnL | Max drawdown | Longest recovery | Ending bankroll |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for strategy in STRATEGIES:
        simulation = simulate_strategy(all_rows, strategy)
        results = simulation["results"]
        bets = simulation["stage_bets"]
        all_trade_results.extend(results)
        all_stage_bets.extend(bets)

        wins = sum(1 for r in results if r["status"] == "win")
        no_wins = sum(1 for r in results if r["status"] == "no_win")
        count = len(results)
        net = sum(float(r["net_pnl_usdt"]) for r in results)
        max_dd, longest_recovery, current_dd = drawdown_and_recovery(results)
        no_win_rate = (no_wins / count * 100) if count else 0.0
        ending_cash = STARTING_BANKROLL + net
        dataset_days = len(all_rows) / 288
        signals_per_day = (
            simulation["accepted_signals"] / dataset_days
            if dataset_days else 0.0
        )
        confirmation_failure_rate = (
            simulation["confirmation_failures"] /
            simulation["signal_candidates"] * 100
            if simulation["signal_candidates"] else 0.0
        )

        stage_counts = Counter(
            int(bet["stage"]) for bet in bets
        )
        stage_wins = Counter(
            int(bet["stage"]) for bet in bets if bet["outcome"] == "win"
        )
        stage_losses = Counter(
            int(bet["stage"]) for bet in bets if bet["outcome"] == "loss"
        )
        stage_flats = Counter(
            int(bet["stage"]) for bet in bets if bet["outcome"] == "flat_refund"
        )

        summary_rows.append({
            "strategy": strategy["name"],
            "trigger_candles": strategy["trigger"],
            "confirmations": strategy["confirmations"],
            "stakes_usdt": "/".join(str(x) for x in strategy["stakes"]),
            "signal_candidates": simulation["signal_candidates"],
            "accepted_signals": simulation["accepted_signals"],
            "confirmation_failures": simulation["confirmation_failures"],
            "confirmation_failure_rate_pct": round(confirmation_failure_rate, 4),
            "signals_per_day": round(signals_per_day, 4),
            "completed_ladders": count,
            "winning_ladders": wins,
            "no_win_ladders": no_wins,
            "no_win_rate_pct": round(no_win_rate, 4),
            "stage_bets_placed": len(bets),
            "flat_refunds": sum(1 for b in bets if b["outcome"] == "flat_refund"),
            "total_net_pnl_usdt": round(net, 4),
            "max_drawdown_usdt": round(max_dd, 4),
            "longest_completed_recovery_days": round(longest_recovery, 2),
            "current_open_drawdown_days": round(current_dd, 2),
            "starting_bankroll_usdt": STARTING_BANKROLL,
            "ending_bankroll_usdt": round(ending_cash, 4),
            "minimum_realized_bankroll_usdt": round(
                min([STARTING_BANKROLL] + [
                    float(r["cash_after_ladder_usdt"]) for r in results
                ]), 4
            ),
            "incomplete_ladders": simulation["incomplete_ladders"],
            "underfunded_ladders": simulation["underfunded_ladders"],
        })

        report_lines.append(
            f"| {strategy['name']} | {simulation['accepted_signals']:,} | "
            f"{signals_per_day:.2f} | {count:,} | {wins:,} | {no_wins:,} | "
            f"${net:,.2f} | ${max_dd:,.2f} | "
            f"{longest_recovery:.1f} days | ${ending_cash:,.2f} |"
        )

        # Stage-level outcomes.
        for stage in range(1, len(strategy["stakes"]) + 1):
            placed = stage_counts.get(stage, 0)
            won = stage_wins.get(stage, 0)
            stage_summary = {
                "strategy": strategy["name"],
                "stage": stage,
                "stake_usdt": strategy["stakes"][stage - 1],
                "bets_placed": placed,
                "wins": won,
                "losses": stage_losses.get(stage, 0),
                "flat_refunds": stage_flats.get(stage, 0),
                "win_rate_of_bets_placed_pct": round(
                    won / placed * 100, 4
                ) if placed else 0.0,
            }
            # Store stage metrics in the annual output file separately below.
            annual_rows.append({
                "row_type": "stage_summary",
                **stage_summary,
                "year": "",
                "completed_ladders": "",
                "winning_ladders": "",
                "no_win_ladders": "",
                "net_pnl_usdt": "",
                "max_drawdown_usdt": "",
            })

        # Annual and monthly PnL are attributed to ladder completion date.
        annual = defaultdict(float)
        monthly = defaultdict(float)
        for result in results:
            completion = datetime.fromtimestamp(
                int(result["completion_time_ms"]) / 1000, tz=timezone.utc
            )
            annual[completion.year] += float(result["net_pnl_usdt"])
            monthly[completion.strftime("%Y-%m")] += float(result["net_pnl_usdt"])

        for year in YEARS:
            year_results = [
                r for r in results
                if datetime.fromtimestamp(
                    int(r["completion_time_ms"]) / 1000, tz=timezone.utc
                ).year == year
            ]
            annual_rows.append({
                "row_type": "annual",
                "strategy": strategy["name"],
                "stage": "",
                "stake_usdt": "",
                "bets_placed": "",
                "wins": "",
                "losses": "",
                "flat_refunds": "",
                "win_rate_of_bets_placed_pct": "",
                "year": year,
                "completed_ladders": len(year_results),
                "winning_ladders": sum(1 for r in year_results if r["status"] == "win"),
                "no_win_ladders": sum(1 for r in year_results if r["status"] == "no_win"),
                "net_pnl_usdt": round(annual[year], 4),
                "max_drawdown_usdt": "",
            })

        for month, pnl in sorted(monthly.items()):
            monthly_rows.append({
                "strategy": strategy["name"],
                "month_utc": month,
                "net_pnl_usdt": round(pnl, 4),
                "completed_ladders": sum(
                    1 for r in results
                    if datetime.fromtimestamp(
                        int(r["completion_time_ms"]) / 1000, tz=timezone.utc
                    ).strftime("%Y-%m") == month
                ),
            })

    write_csv(
        "strategy_summary_2020_2023.csv",
        summary_rows,
        list(summary_rows[0].keys()),
    )

    if all_trade_results:
        write_csv(
            "strategy_trade_log_2020_2023.csv",
            all_trade_results,
            list(all_trade_results[0].keys()),
        )
    if all_stage_bets:
        write_csv(
            "strategy_stage_log_2020_2023.csv",
            all_stage_bets,
            list(all_stage_bets[0].keys()),
        )
    if annual_rows:
        write_csv(
            "strategy_annual_and_stage_results_2020_2023.csv",
            annual_rows,
            list(annual_rows[0].keys()),
        )
    if monthly_rows:
        write_csv(
            "strategy_monthly_results_2020_2023.csv",
            monthly_rows,
            list(monthly_rows[0].keys()),
        )

    report_lines.extend([
        "",
        "## Data validation",
        "",
        f"- Duplicate timestamps: {duplicate_count}",
        f"- Missing 5-minute intervals: {len(gaps)}",
        "- Strategy simulation runs only if the combined dataset has no missing intervals.",
        "- Annual/monthly PnL is attributed to ladder completion date.",
        "- A no-win ladder means no stage produced an opposite-direction win; flat stages are refunded.",
        "- For V8, failed confirmations are counted separately from completed ladder no-wins.",
        "- Incomplete ladders at the end of the dataset are excluded from realized PnL.",
        "",
        "## Annual results",
        "",
        "| Strategy | Year | Completed ladders | Winning ladders | No-win ladders | Net PnL |",
        "|---|---:|---:|---:|---:|---:|",
    ])

    for row in annual_rows:
        if row["row_type"] == "annual":
            report_lines.append(
                f"| {row['strategy']} | {row['year']} | {row['completed_ladders']} | "
                f"{row['winning_ladders']} | {row['no_win_ladders']} | "
                f"${row['net_pnl_usdt']:,.2f} |"
            )

    report_text = "\n".join(report_lines) + "\n"
    print(report_text)

    with open("backtest_report_2020_2023.md", "w", encoding="utf-8") as handle:
        handle.write(report_text)

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write(report_text)


if __name__ == "__main__":
    main()
