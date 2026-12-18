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
    Gap-aware historical replay. Gaps reset the streak and cancel unfinished
    ladders. Settled stage P&L before a gap is retained.
    """
    directions = candle_directions(rows)
    timestamps = [int(c[0]) for c in rows]
    n = len(rows)
    trigger = strategy["trigger"]
    confirmations = strategy["confirmations"]
    stakes = strategy["stakes"]

    results = []
    stage_bets = []
    index = 0
    streak_direction = None
    streak_length = 0
    cash = float(STARTING_BANKROLL)

    signal_candidates = 0
    accepted_signals = 0
    confirmation_failures = 0
    gap_events = 0
    missing_intervals = 0
    cancelled_ladders_at_gap = 0
    cancelled_ladders_at_end = 0
    signals_blocked_before_entry_by_gap = 0
    skipped_stages = 0

    def stamp(i):
        return datetime.fromtimestamp(timestamps[i] / 1000, tz=timezone.utc).isoformat()

    while index < n:
        # Count each gap exactly once, when processing the first post-gap candle.
        if index > 0 and timestamps[index] != timestamps[index - 1] + STEP_MS:
            delta = timestamps[index] - timestamps[index - 1]
            gap_events += 1
            missing_intervals += max(0, delta // STEP_MS - 1)
            streak_direction = None
            streak_length = 0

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

        confirmation_ok = True
        for offset in range(1, confirmations + 1):
            confirmation_index = signal_index + offset
            if confirmation_index >= n:
                confirmation_ok = False
                cancelled_ladders_at_end += 1
                index = n
                break
            if timestamps[confirmation_index] != timestamps[confirmation_index - 1] + STEP_MS:
                confirmation_ok = False
                index = confirmation_index
                break
            if directions[confirmation_index] != signal_direction:
                confirmation_ok = False
                confirmation_failures += 1
                index = confirmation_index
                break

        if not confirmation_ok:
            if index >= n:
                break
            continue

        accepted_signals += 1
        entry_index = signal_index + confirmations + 1
        if entry_index >= n:
            cancelled_ladders_at_end += 1
            break

        # A gap before entry blocks this signal; the next loop resets the streak.
        if timestamps[entry_index] != timestamps[entry_index - 1] + STEP_MS:
            signals_blocked_before_entry_by_gap += 1
            index = entry_index
            continue

        ladder_net = 0.0
        stage_outcomes = []
        winning_stage = None
        last_used_index = entry_index - 1
        cancel_reason = None

        for stage_number, stake in enumerate(stakes, start=1):
            candle_index = entry_index + stage_number - 1
            if candle_index >= n:
                cancel_reason = "dataset_end"
                cancelled_ladders_at_end += 1
                break
            if timestamps[candle_index] != timestamps[candle_index - 1] + STEP_MS:
                cancel_reason = "gap"
                cancelled_ladders_at_gap += 1
                break

            last_used_index = candle_index
            candle_direction = directions[candle_index]

            if cash < stake:
                outcome = "skipped_insufficient_balance"
                stage_net = 0.0
                skipped_stages += 1
            elif candle_direction == -signal_direction:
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
            stage_outcomes.append(outcome)
            stage_bets.append({
                "strategy": strategy["name"],
                "signal_time_utc": stamp(signal_index),
                "stage": stage_number,
                "stake_usdt": stake,
                "bet_time_utc": stamp(candle_index),
                "signal_direction": "UP" if signal_direction == 1 else "DOWN",
                "bet_direction": "DOWN" if signal_direction == 1 else "UP",
                "candle_result": (
                    "UP" if candle_direction == 1
                    else "DOWN" if candle_direction == -1
                    else "FLAT"
                ),
                "outcome": outcome,
                "net_pnl_usdt": round(stage_net, 8),
                "cash_after_stage_usdt": round(cash, 8),
            })

            if outcome == "win":
                break

        if cancel_reason == "gap":
            status = "cancelled_by_gap"
        elif cancel_reason == "dataset_end":
            status = "cancelled_at_dataset_end"
        else:
            status = "win" if winning_stage is not None else "no_win"

        # Keep all realized partial-stage P&L in the event log and final bankroll.
        if stage_outcomes:
            results.append({
                "strategy": strategy["name"],
                "signal_time_ms": timestamps[signal_index],
                "signal_time_utc": stamp(signal_index),
                "entry_time_utc": stamp(entry_index),
                "completion_time_ms": timestamps[last_used_index],
                "completion_time_utc": stamp(last_used_index),
                "signal_direction": "UP" if signal_direction == 1 else "DOWN",
                "winning_stage": winning_stage or "",
                "status": status,
                "stages_placed": sum(1 for x in stage_outcomes if x != "skipped_insufficient_balance"),
                "stages_skipped": stage_outcomes.count("skipped_insufficient_balance"),
                "flat_refunds": stage_outcomes.count("flat_refund"),
                "losses": stage_outcomes.count("loss"),
                "net_pnl_usdt": round(ladder_net, 8),
                "cash_after_ladder_usdt": round(cash, 8),
                "stage_outcomes": ";".join(stage_outcomes),
            })

        if cancel_reason == "gap":
            index = last_used_index + 1
            streak_direction = None
            streak_length = 0
            continue
        if cancel_reason == "dataset_end":
            break

        # The last used ladder candle seeds the next streak.
        final_direction = directions[last_used_index]
        streak_direction = final_direction if final_direction != 0 else None
        streak_length = 1 if final_direction != 0 else 0
        index = last_used_index + 1

    return {
        "results": results,
        "stage_bets": stage_bets,
        "signal_candidates": signal_candidates,
        "accepted_signals": accepted_signals,
        "confirmation_failures": confirmation_failures,
        "gap_events": gap_events,
        "missing_intervals": missing_intervals,
        "cancelled_ladders_at_gap": cancelled_ladders_at_gap,
        "cancelled_ladders_at_end": cancelled_ladders_at_end,
        "signals_blocked_before_entry_by_gap": signals_blocked_before_entry_by_gap,
        "skipped_stages": skipped_stages,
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


def drawdown_and_recovery_from_stages(stage_bets):
    """Calculate drawdown on each settled stage, not only ladder net results."""
    cumulative = 0.0
    peak = 0.0
    peak_time = None
    max_drawdown = 0.0
    longest_recovery_days = 0.0
    current_drawdown_days = 0.0
    in_drawdown = False
    last_time = None

    for bet in stage_bets:
        cumulative += float(bet["net_pnl_usdt"])
        timestamp = datetime.fromisoformat(
            bet["bet_time_utc"].replace("Z", "+00:00")
        ).timestamp() * 1000
        last_time = timestamp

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

    if in_drawdown and peak_time is not None and last_time is not None:
        current_drawdown_days = (last_time - peak_time) / 86400000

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
        raise RuntimeError(f"Data validation failed: {duplicate_count} duplicate candle timestamps.")

    gaps = []
    for previous, current in zip(timestamps, timestamps[1:]):
        delta = current - previous
        if delta > STEP_MS:
            gaps.append({
                "previous_open_time_ms": previous,
                "next_open_time_ms": current,
                "missing_5m_intervals": delta // STEP_MS - 1,
            })
        elif delta < STEP_MS:
            raise RuntimeError(
                f"Data validation failed: non-increasing or overlapping timestamps at {previous} and {current}."
            )

    year_quality = []
    for year in YEARS:
        year_rows = yearly_rows[year]
        year_times = [int(row[0]) for row in year_rows]
        expected = (366 if year % 4 == 0 else 365) * 24 * 12
        year_gaps = [(a, b) for a, b in zip(year_times, year_times[1:]) if b - a > STEP_MS]
        missing = sum((b - a) // STEP_MS - 1 for a, b in year_gaps)
        year_quality.append({
            "year": year,
            "candles": len(year_rows),
            "expected_5m_candles": expected,
            "missing_5m_intervals": missing,
            "gap_events": len(year_gaps),
            "duplicates": 0,
            "first_open_utc": datetime.fromtimestamp(year_times[0] / 1000, tz=timezone.utc).isoformat(),
            "last_open_utc": datetime.fromtimestamp(year_times[-1] / 1000, tz=timezone.utc).isoformat(),
        })

    gap_rows = []
    for gap in gaps:
        gap_rows.append({
            **gap,
            "previous_open_utc": datetime.fromtimestamp(gap["previous_open_time_ms"] / 1000, tz=timezone.utc).isoformat(),
            "next_open_utc": datetime.fromtimestamp(gap["next_open_time_ms"] / 1000, tz=timezone.utc).isoformat(),
        })

    write_csv("data_quality_2020_2023.csv", year_quality, list(year_quality[0].keys()))
    if gap_rows:
        write_csv("gap_details_2020_2023.csv", gap_rows, list(gap_rows[0].keys()))

    all_trade_results = []
    all_stage_bets = []
    summary_rows = []
    annual_rows = []
    monthly_rows = []
    stage_summary_rows = []

    total_days = (timestamps[-1] - timestamps[0] + STEP_MS) / 86400000
    total_missing_intervals = sum(g["missing_5m_intervals"] for g in gaps)
    report_lines = [
        "# BTCUSDT 5-minute strategy comparison: 2020-2023",
        "",
        f"- Candles: {len(all_rows):,}",
        f"- Period: {datetime.fromtimestamp(timestamps[0]/1000, tz=timezone.utc).date()} to {datetime.fromtimestamp(timestamps[-1]/1000, tz=timezone.utc).date()}",
        f"- Missing 5-minute intervals: {total_missing_intervals}",
        f"- Data gap events: {len(gaps)}",
        f"- Entry price assumption: {ENTRY_PRICE:.2f} USDT",
        f"- Starting bankroll per strategy: {STARTING_BANKROLL:.2f} USDT",
        "- Flat candle: stake refunded; ladder advances to the next stage.",
        "- Same-direction candle: stage loses its stake.",
        "- Opposite-direction candle: stage wins and returns 1 USDT per 0.53 USDT contract.",
        "- Insufficient stage balance: that stage is skipped; later stages are checked independently.",
        "- A gap resets the streak and cancels an unfinished ladder; prior settled stage P&L is retained.",
        "- No fees, slippage, live quote variation, or order rejections are modeled.",
        "",
        "## Strategy results",
        "",
        "| Strategy | Signals/day | Confirmed signals | Confirmation failures | Completed ladders | Wins | No-win | Gap-cancelled | Skipped stages | Net PnL | Max DD ladder/stage | Longest recovery ladder/stage | Ending bankroll |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]

    for strategy in STRATEGIES:
        simulation = simulate_strategy(all_rows, strategy)
        results = simulation["results"]
        bets = simulation["stage_bets"]
        all_trade_results.extend(results)
        all_stage_bets.extend(bets)

        completed = [r for r in results if r["status"] in ("win", "no_win")]
        wins = sum(1 for r in completed if r["status"] == "win")
        no_wins = sum(1 for r in completed if r["status"] == "no_win")
        cancelled_gap = sum(1 for r in results if r["status"] == "cancelled_by_gap")
        cancelled_end = sum(1 for r in results if r["status"] == "cancelled_at_dataset_end")
        net = sum(float(r["net_pnl_usdt"]) for r in results)
        max_dd, longest_recovery, current_dd = drawdown_and_recovery(results)
        stage_max_dd, stage_longest_recovery, stage_current_dd = drawdown_and_recovery_from_stages(bets)
        minimum_stage_cash = min(
            [STARTING_BANKROLL] + [float(b["cash_after_stage_usdt"]) for b in bets]
        )
        no_win_rate = no_wins / len(completed) * 100 if completed else 0.0
        ending_cash = simulation["ending_cash"]
        signals_per_day = simulation["accepted_signals"] / total_days if total_days else 0.0
        confirmation_failure_rate = (
            simulation["confirmation_failures"] / simulation["signal_candidates"] * 100
            if simulation["signal_candidates"] else 0.0
        )

        placed_bets = [b for b in bets if b["outcome"] != "skipped_insufficient_balance"]
        stage_counts = Counter(int(b["stage"]) for b in placed_bets)
        stage_wins = Counter(int(b["stage"]) for b in placed_bets if b["outcome"] == "win")
        stage_losses = Counter(int(b["stage"]) for b in placed_bets if b["outcome"] == "loss")
        stage_flats = Counter(int(b["stage"]) for b in placed_bets if b["outcome"] == "flat_refund")
        stage_skips = Counter(int(b["stage"]) for b in bets if b["outcome"] == "skipped_insufficient_balance")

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
            "completed_ladders": len(completed),
            "winning_ladders": wins,
            "no_win_ladders": no_wins,
            "no_win_rate_pct": round(no_win_rate, 4),
            "ladders_cancelled_at_gap": cancelled_gap,
            "ladders_cancelled_at_dataset_end": cancelled_end,
            "signals_blocked_before_entry_by_gap": simulation["signals_blocked_before_entry_by_gap"],
            "stage_bets_logged": len(bets),
            "flat_refunds": sum(1 for b in bets if b["outcome"] == "flat_refund"),
            "stages_skipped_insufficient_balance": simulation["skipped_stages"],
            "total_net_pnl_usdt": round(net, 4),
            "max_drawdown_ladder_level_usdt": round(max_dd, 4),
            "max_drawdown_stage_level_usdt": round(stage_max_dd, 4),
            "longest_recovery_ladder_level_days": round(longest_recovery, 2),
            "longest_recovery_stage_level_days": round(stage_longest_recovery, 2),
            "current_open_drawdown_ladder_level_days": round(current_dd, 2),
            "current_open_drawdown_stage_level_days": round(stage_current_dd, 2),
            "starting_bankroll_usdt": STARTING_BANKROLL,
            "minimum_stage_balance_usdt": round(minimum_stage_cash, 4),
            "ending_bankroll_usdt": round(ending_cash, 4),
            "minimum_realized_bankroll_usdt": round(
                min([STARTING_BANKROLL] + [float(r["cash_after_ladder_usdt"]) for r in results]), 4
            ),
            "gap_events_encountered": simulation["gap_events"],
            "missing_5m_intervals_encountered": simulation["missing_intervals"],
        })

        report_lines.append(
            f"| {strategy['name']} | {signals_per_day:.2f} | {simulation['accepted_signals']:,} | "
            f"{simulation['confirmation_failures']:,} | {len(completed):,} | {wins:,} | {no_wins:,} | "
            f"{cancelled_gap:,} | {simulation['skipped_stages']:,} | {net:,.2f} | "
            f"{max_dd:,.2f} / {stage_max_dd:,.2f} | "
            f"{longest_recovery:.1f} / {stage_longest_recovery:.1f} days | {ending_cash:,.2f} |"
        )

        for stage, stake in enumerate(strategy["stakes"], start=1):
            placed = stage_counts.get(stage, 0)
            won = stage_wins.get(stage, 0)
            stage_summary_rows.append({
                "strategy": strategy["name"],
                "stage": stage,
                "stake_usdt": stake,
                "bets_placed": placed,
                "wins": won,
                "losses": stage_losses.get(stage, 0),
                "flat_refunds": stage_flats.get(stage, 0),
                "skipped_insufficient_balance": stage_skips.get(stage, 0),
                "win_rate_of_bets_placed_pct": round(won / placed * 100, 4) if placed else 0.0,
            })

        annual_pnl = defaultdict(float)
        monthly_pnl = defaultdict(float)
        for result in results:
            completion = datetime.fromtimestamp(int(result["completion_time_ms"]) / 1000, tz=timezone.utc)
            annual_pnl[completion.year] += float(result["net_pnl_usdt"])
            monthly_pnl[completion.strftime("%Y-%m")] += float(result["net_pnl_usdt"])

        for year in YEARS:
            year_results = [
                r for r in results
                if datetime.fromtimestamp(int(r["completion_time_ms"]) / 1000, tz=timezone.utc).year == year
            ]
            annual_rows.append({
                "strategy": strategy["name"],
                "year": year,
                "ladders_with_realized_results": len(year_results),
                "winning_ladders": sum(1 for r in year_results if r["status"] == "win"),
                "no_win_ladders": sum(1 for r in year_results if r["status"] == "no_win"),
                "cancelled_by_gap": sum(1 for r in year_results if r["status"] == "cancelled_by_gap"),
                "cancelled_at_dataset_end": sum(1 for r in year_results if r["status"] == "cancelled_at_dataset_end"),
                "net_pnl_usdt": round(annual_pnl[year], 4),
            })

        for month, pnl in sorted(monthly_pnl.items()):
            monthly_rows.append({
                "strategy": strategy["name"],
                "month_utc": month,
                "net_pnl_usdt": round(pnl, 4),
                "ladders_with_realized_results": sum(
                    1 for r in results
                    if datetime.fromtimestamp(int(r["completion_time_ms"]) / 1000, tz=timezone.utc).strftime("%Y-%m") == month
                ),
            })

    write_csv("strategy_summary_2020_2023.csv", summary_rows, list(summary_rows[0].keys()))
    write_csv("strategy_annual_results_2020_2023.csv", annual_rows, list(annual_rows[0].keys()))
    write_csv("strategy_monthly_results_2020_2023.csv", monthly_rows, list(monthly_rows[0].keys()))
    write_csv("strategy_stage_summary_2020_2023.csv", stage_summary_rows, list(stage_summary_rows[0].keys()))

    if all_trade_results:
        write_csv("strategy_trade_log_2020_2023.csv", all_trade_results, list(all_trade_results[0].keys()))
    if all_stage_bets:
        write_csv("strategy_stage_log_2020_2023.csv", all_stage_bets, list(all_stage_bets[0].keys()))

    report_lines.extend([
        "",
        "## Data quality",
        "",
        f"- Duplicate timestamps: {duplicate_count}",
        f"- Missing-candle gap events: {len(gaps)}",
        f"- Missing 5-minute intervals: {total_missing_intervals}",
        "- Streaks reset at gaps; unfinished ladders are cancelled at gaps.",
        "- P&L from stages completed before a gap is retained.",
        "- Annual/monthly P&L is attributed to the last candle with a realized stage outcome.",
        "",
        "## Annual results",
        "",
        "| Strategy | Year | Ladders with realized results | Wins | No-win | Gap-cancelled | Net PnL |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for row in annual_rows:
        report_lines.append(
            f"| {row['strategy']} | {row['year']} | {row['ladders_with_realized_results']} | "
            f"{row['winning_ladders']} | {row['no_win_ladders']} | {row['cancelled_by_gap']} | "
            f"{row['net_pnl_usdt']:,.2f} |"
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
