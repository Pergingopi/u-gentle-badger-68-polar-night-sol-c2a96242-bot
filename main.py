#!/usr/bin/env python3
"""Polar Night SOL hourly sprint bot (bars-replay/v1).

A small momentum rotator. Each bar it records closes and a 12-bar EMA;
every fourth bar it ranks the universe by 0.6 * 6-hour return +
0.4 * 18-hour return among names trending above their EMA, holds the
top three near a fifth of equity apiece, and otherwise waits in cash.
Holdings whose blended score drops under -0.5% are sold immediately,
on any bar. The point is asymmetry against buy-and-hold: participate
in the strongest hourly trends, refuse the rest, keep drawdown shallow.
No clock, no environment, no randomness - two runs agree byte for byte.
"""

import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)
import makefun_bars

FAST_BARS = 6
SLOW_BARS = 18
EMA_SPAN = 12
MAX_POSITIONS = 3
TARGET_WEIGHT_BPS = 2000
REBALANCE_PERIOD = 4
EXIT_THRESHOLD = -0.005
SLIPPAGE_CAP_BPS = 150
MIN_NOTIONAL = 1_000_000  # 1 USDC in raw units


class MomentumBot:
    def __init__(self):
        self.closes = {}
        self.ema = {}

    def observe(self, state):
        alpha = 2.0 / (EMA_SPAN + 1)
        for symbol in state.symbols:
            close = state.close(symbol)
            if close is None:
                continue
            self.closes.setdefault(symbol, []).append(close)
            previous = self.ema.get(symbol)
            self.ema[symbol] = close if previous is None else (
                alpha * close + (1.0 - alpha) * previous
            )

    def blended_return(self, symbol):
        closes = self.closes.get(symbol, [])
        if len(closes) < SLOW_BARS + 1:
            return None
        fast = closes[-1] / closes[-1 - FAST_BARS] - 1.0
        slow = closes[-1] / closes[-1 - SLOW_BARS] - 1.0
        return fast, 0.6 * fast + 0.4 * slow

    def entry_score(self, symbol):
        blended = self.blended_return(symbol)
        if blended is None:
            return None
        fast, score = blended
        closes = self.closes[symbol]
        if fast <= 0 or closes[-1] <= self.ema.get(symbol, closes[-1]):
            return None
        return score

    def sell_order(self, symbol, qty):
        return {
            "side": "sell",
            "symbol": symbol,
            "qty": qty,
            "max_slippage_bps": SLIPPAGE_CAP_BPS,
        }

    def decide(self, state, batch):
        self.observe(state)
        if state.warming_up:
            return []

        # Immediate exits, checked on every bar.
        exits = []
        for symbol, holding in sorted(state.positions.items()):
            blended = self.blended_return(symbol)
            if holding.qty > 0 and blended and blended[1] < EXIT_THRESHOLD:
                exits.append(self.sell_order(symbol, holding.qty))
        if exits:
            return exits

        if (state.seq - state.warmup_bars) % REBALANCE_PERIOD != 0:
            return []

        scored = [
            (self.entry_score(symbol), symbol)
            for symbol in state.symbols
            if self.entry_score(symbol) is not None
        ]
        wanted = [symbol for _, symbol in sorted(scored, reverse=True)[:MAX_POSITIONS]]

        rotations = [
            self.sell_order(symbol, holding.qty)
            for symbol, holding in sorted(state.positions.items())
            if holding.qty > 0 and symbol not in wanted
        ]
        if rotations:
            return rotations

        orders = []
        cash = state.cash
        for symbol in wanted:
            target = state.equity * TARGET_WEIGHT_BPS // 10_000
            held = state.positions.get(symbol)
            current = state.value(symbol, held.qty) if held else 0
            spend = min(target - current, cash, state.weight_room(symbol))
            if spend >= MIN_NOTIONAL:
                orders.append({
                    "side": "buy",
                    "symbol": symbol,
                    "notional_quote_units": spend,
                    "max_slippage_bps": SLIPPAGE_CAP_BPS,
                })
                cash -= spend
        return orders


bot = MomentumBot()

if __name__ == "__main__":
    makefun_bars.run(bot.decide)
