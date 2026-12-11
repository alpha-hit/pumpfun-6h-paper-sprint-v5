#!/usr/bin/env python3
"""Coiled Spring v5 -- a deterministic paper-trading bot for make.fun's
Pump.fun 6H Paper Sprint (pumpfun-replay/v2 harness), fifth edition.

Line protocol (pumpfun-replay/v2) over stdin/stdout:

  hello -> {"type": "hello", "protocol": "pumpfun-replay/v2", "seed": ...,
            "universe": {...}, "capital": {"lamports": "10000000000"},
            "caps": {"max_open_positions": 5,
                     "max_order_bps_of_real_reserve": 100,
                     "max_orders_per_batch": 16, "shorts": false,
                     "leverage": false},
            "latency_slots": 2,
            "fees": {"protocol_bps_fallback": 95, "creator_bps_fallback": 30,
                     "base_fee_lamports": "5000",
                     "priority_fee_lamports": "100000",
                     "failed_tx_bps": 200}}
  batch -> {"type": "batch", "seq": n, "slot": s, "events": [...],
            "marks": [...], "fills": [...],
            "account": {"cash_lamports": ..., "positions": [...]}}
  done  -> {"type": "done", "seq": n, "reason": "end_of_data", "account": {...}}

The bot answers every batch with one reply line:
  {"type": "reply", "seq": n, "orders": [...]}
Buy:  {"side": "buy", "client_id": "b000001", "mint": "...",
       "quote_lamports": "200000000", "max_slippage_bps": 500}
Sell: {"side": "sell", "client_id": "s000001", "mint": "...",
       "token_amount": "12345", "max_slippage_bps": 1000}

Marks are only sent for mints the bot holds or has pending orders on, so
prices come from the batch events themselves: a coin's price is its
bonding-curve price virtual_quote_reserves / virtual_token_reserves.
Orders decided at slot s are filled at slot s + latency_slots (2 slots).

Strategy (original design, written for this edition -- deliberately
different from all four earlier editions):

  * Editions 1 and 2 bought young coins on their FIRST fast push, still
    near their peak. Edition 3 bought the DIP after that push and the
    reclaim back up. Edition 4 bought a SLOW, steady staircase climb.
    This edition buys none of those: it buys a CONSOLIDATION BREAKOUT.
    A coin must first run up, then go FLAT -- coil sideways in a tight
    range for at least 600 slots while buyers keep accumulating -- and
    only then break UP out of the top of its range on a surge of fresh
    buy volume. A spike never coils, a dip never coils, a staircase
    never goes flat: the coil is a different shape from every earlier
    entry, and a coin that never consolidates is never bought.
  * Entry filter (all integer ratios, no floats): coin 300..9000 slots
    old; price at least 1.6x launch but no more than 3.5x; the price 600
    slots ago was already at least 1.5x launch (the run-up happened
    BEFORE the coil, not during it); over the last 600 slots the price
    stayed inside a 1.15x band (max/min of 60-slot snapshots); the
    current price breaks at least 1.06x above the top of that band; buy
    volume in the last 120 slots is at least 1.5x the buy volume of the
    120 slots before it and at least 0.4 SOL (the breakout arrives on
    fresh money, not on old volume); buys are at least 2x sells over
    the last 600 slots; 20+ trades total with 5+ in the last 600 slots
    and a trade in the last 60 slots; real SOL reserve at least 6 SOL.
  * Sizing is coil-width scaled, not fixed and not conviction-tiered:
    the tighter the coil, the bigger the spring -- 0.18 SOL when the
    600-slot range is at most 1.08x wide, 0.12 SOL up to 1.12x, 0.08 SOL
    otherwise; halved while marked equity is under 9.5 SOL. Every buy
    is capped by the harness rule (one reply may spend at most 1% of a
    mint's real SOL reserve). At most 1 new buy per batch, at most 5
    open positions, never twice in the same coin.
  * Exits: sell half at +20%; a trailing stop armed at +25% sells the
    rest if it falls back to +12%. The signature exit is the FAILED
    BREAKOUT: if, within 600 slots of entry, the price falls back
    BELOW the top of the range it broke out of while the position is up
    less than +5%, the breakout was a fake and the whole position goes.
    Full exit also on a -9% stop loss, a -15% drawdown from the best
    price since entry, a 1500-slot time exit (1000 slots if the position
    never reached +5%), a 900-slot stale-coin exit, or immediately when
    the coin completes.
  * Risk brakes: no new entries if marked equity falls under 9.4 SOL;
    after a failed-breakout or stop-loss exit at a loss, no new entries
    for 900 slots (a market that just faked a breakout is not re-entered
    hot). Entry prices use the true cost basis -- quote spent per token
    received from the fill -- not the pre-fill curve price, so small
    losses are not misread as wins. The harness flattens everything at
    the end of the window.

Everything is a pure function of the batches seen so far: integer math
only, no wall clock, no randomness, no network, no future data, and all
iteration over sorted keys, so two runs on the same replay produce
byte-identical replies.
"""

import json
import sys

LAMPORTS_PER_SOL = 1_000_000_000

# --- strategy knobs (all in lamports / slots / integer ratios) -------------
# Entry: age window.
MIN_AGE_SLOTS = 300
MAX_AGE_SLOTS = 9000
# Entry: run-up vs launch price.
RUNUP_NUM = 160                        # price >= 1.6x launch
RUNUP_DEN = 100
RUNUP_CAP_NUM = 350                    # price <= 3.5x launch
RUNUP_CAP_DEN = 100
COIL_OLD_NUM = 150                     # price 600 slots ago >= 1.5x launch
COIL_OLD_DEN = 100
# Consolidation window: snapshots every 60 slots, last 600 slots.
SNAP_EVERY_SLOTS = 60
COIL_WINDOW_SLOTS = 600
COIL_WIDTH_NUM = 115                   # range max/min <= 1.15x
COIL_WIDTH_DEN = 100
BREAKOUT_NUM = 106                     # price >= 1.06x range top
BREAKOUT_DEN = 100
# Volume surge: last 120 slots vs the 120 before them.
SURGE_WINDOW_SLOTS = 120
SURGE_NUM = 3                          # surge buys >= 1.5x prior buys
SURGE_DEN = 2
MIN_SURGE_BUY_LAMPORTS = 400_000_000   # 0.4 SOL of buys in the surge window
# Buy dominance over the coil window.
DOM_NUM = 2                            # buys >= 2x sells in last 600 slots
DOM_DEN = 1
MIN_TRADES = 20
MIN_TRADES_COIL = 5                    # trades in the last 600 slots
RECENT_TRADE_SLOTS = 60
MIN_REAL_RESERVE_LAMPORTS = 6_000_000_000   # 6 SOL real reserve
# Sizing by coil width (tighter coil -> bigger spring).
TIGHT_BUY_LAMPORTS = 180_000_000       # 0.18 SOL, range <= 1.08x
TIGHT_WIDTH_NUM = 108
TIGHT_WIDTH_DEN = 100
MID_BUY_LAMPORTS = 120_000_000         # 0.12 SOL, range <= 1.12x
MID_WIDTH_NUM = 112
MID_WIDTH_DEN = 100
LOOSE_BUY_LAMPORTS = 80_000_000        # 0.08 SOL otherwise
MIN_BUY_LAMPORTS = 20_000_000          # 0.02 SOL floor
LOW_EQUITY_LAMPORTS = 9_500_000_000    # halve size under 9.5 SOL equity
# Exits.
PARTIAL_NUM = 120                      # sell half at +20%
PARTIAL_DEN = 100
TRAIL_ARM_NUM = 125                    # arm trailing stop at +25%
TRAIL_ARM_DEN = 100
TRAIL_EXIT_NUM = 112                   # exit rest if back to +12%
TRAIL_EXIT_DEN = 100
STOP_LOSS_NUM = 91                     # -9%
STOP_LOSS_DEN = 100
DRAWDOWN_NUM = 85                      # -15% from peak since entry
DRAWDOWN_DEN = 100
MAX_HOLD_SLOTS = 1500
MAX_HOLD_SLOTS_COLD = 1000             # if it never reached +5%
COLD_NUM = 105                         # +5%
COLD_DEN = 100
STALE_EXIT_SLOTS = 900
FAILED_BREAKOUT_SLOTS = 600            # fake-out window after entry
FAILED_BREAKOUT_GAIN_NUM = 105         # only while up < +5%
FAILED_BREAKOUT_GAIN_DEN = 100
# Risk brakes.
EQUITY_BRAKE_LAMPORTS = 9_400_000_000  # stop new entries under 9.4 SOL
LOSS_PAUSE_SLOTS = 900                 # pause after a loss exit
BUY_SLIPPAGE_BPS = 500
SELL_SLIPPAGE_BPS = 1000
CASH_RESERVE_LAMPORTS = 5_000_000      # keep a little cash for tx fees


def to_int(value):
    """Parse a u64 that arrives as a JSON string (or, defensively, a number)."""
    if type(value) is int:
        return value
    return int(str(value))


def price_at_least(vq, vt, b_vq, b_vt, num, den):
    """True when vq/vt >= (num/den) * (b_vq/b_vt), all integer math."""
    return vq * b_vt * den >= b_vq * vt * num


def price_at_most(vq, vt, b_vq, b_vt, num, den):
    """True when vq/vt <= (num/den) * (b_vq/b_vt), all integer math."""
    return vq * b_vt * den <= b_vq * vt * num


class Coin:
    """Per-mint state tracked from the CreateEvent / TradeEvent stream."""

    __slots__ = ("mint", "birth_slot", "birth_vq", "birth_vt", "vq", "vt",
                 "rq", "rt", "last_trade_slot", "n_trades", "buy_sol",
                 "sell_sol", "complete", "snaps", "last_snap_slot",
                 "trades")

    def __init__(self, mint, slot, vq, vt, rq, rt):
        self.mint = mint
        self.birth_slot = slot
        self.birth_vq = vq
        self.birth_vt = vt
        self.vq = vq
        self.vt = vt
        self.rq = rq
        self.rt = rt
        self.last_trade_slot = slot
        self.n_trades = 0
        self.buy_sol = 0
        self.sell_sol = 0
        self.complete = False
        # Price snapshots (slot, vq, vt), one per SNAP_EVERY_SLOTS.
        self.snaps = [(slot, vq, vt)]
        self.last_snap_slot = slot
        # Recent trades (slot, is_buy, sol_lamports), pruned to the
        # windows the entry filter needs (last 1800 slots).
        self.trades = []

    def note_trade(self, slot, vq, vt, rq, rt, is_buy, sol_amount):
        self.vq = vq
        self.vt = vt
        self.rq = rq
        self.rt = rt
        self.last_trade_slot = slot
        self.n_trades += 1
        if is_buy:
            self.buy_sol += sol_amount
        else:
            self.sell_sol += sol_amount
        self.trades.append((slot, is_buy, sol_amount))
        cutoff = slot - 1800
        while self.trades and self.trades[0][0] < cutoff:
            self.trades.pop(0)
        if slot - self.last_snap_slot >= SNAP_EVERY_SLOTS:
            self.snaps.append((slot, vq, vt))
            self.last_snap_slot = slot
            snap_cutoff = slot - 2 * COIL_WINDOW_SLOTS
            while len(self.snaps) > 1 and self.snaps[0][0] < snap_cutoff:
                self.snaps.pop(0)

    def window_sums(self, end_slot, window):
        """(buy_sol, sell_sol, n_trades) in (end_slot - window, end_slot]."""
        start = end_slot - window
        buy = 0
        sell = 0
        n = 0
        for t_slot, is_buy, sol in self.trades:
            if t_slot <= start or t_slot > end_slot:
                continue
            n += 1
            if is_buy:
                buy += sol
            else:
                sell += sol
        return buy, sell, n

    def coil_stats(self, slot):
        """Range stats over the last COIL_WINDOW_SLOTS of snapshots.

        Returns (range_top_vq, range_top_vt, width_ok, old_price_ok,
        snaps) where snaps are the snapshots strictly older than the
        current slot, or None when there are too few snapshots to judge.
        """
        # Snapshots strictly before now, inside the coil window.
        window = [s for s in self.snaps
                  if s[0] >= slot - COIL_WINDOW_SLOTS and s[0] < slot]
        if len(window) < 5:
            return None
        top_vq, top_vt = window[0][1], window[0][2]
        low_vq, low_vt = window[0][1], window[0][2]
        for _, vq, vt in window:
            if vq * top_vt > top_vq * vt:
                top_vq, top_vt = vq, vt
            if vq * low_vt < low_vq * vt:
                low_vq, low_vt = vq, vt
        # Width: top <= 1.15x low.
        width_ok = top_vq * low_vt * COIL_WIDTH_DEN <= \
            low_vq * top_vt * COIL_WIDTH_NUM
        return (top_vq, top_vt, low_vq, low_vt, width_ok, window)


class Entry:
    """State for one open position, from its fill."""

    __slots__ = ("basis_num", "basis_den", "slot", "peak_vq", "peak_vt",
                 "range_top_vq", "range_top_vt", "half_sold",
                 "reached_cold")

    def __init__(self, basis_num, basis_den, slot, range_top_vq,
                 range_top_vt):
        # Cost basis as a price fraction basis_num/basis_den
        # (lamports per token), from the fill when known.
        self.basis_num = basis_num
        self.basis_den = basis_den
        self.slot = slot
        self.peak_vq = basis_num
        self.peak_vt = basis_den
        self.range_top_vq = range_top_vq
        self.range_top_vt = range_top_vt
        self.half_sold = False
        self.reached_cold = False


class Bot:
    def __init__(self):
        self.cash = 0
        self.max_open_positions = 5
        self.max_order_bps = 100
        self.max_orders = 16
        self.coins = {}            # mint -> Coin
        self.active = set()        # mints young enough to consider entering
        self.entered = set()       # mints we have ever bought (one entry each)
        self.entries = {}          # mint -> Entry (for open positions)
        self.positions = {}        # mint -> token_amount (from account)
        self.pending_buy = {}      # client_id -> (mint, range_top_vq, range_top_vt)
        self.pending_sell = {}     # client_id -> mint
        self.order_seq = 0
        self.first_slot = None
        self.loss_pause_until = None

    # -- hello -----------------------------------------------------------
    def on_hello(self, msg):
        capital = msg.get("capital") or {}
        self.cash = to_int(capital.get("lamports", "10000000000"))
        caps = msg.get("caps") or {}
        self.max_open_positions = int(caps.get("max_open_positions", 5))
        self.max_order_bps = int(caps.get("max_order_bps_of_real_reserve", 100))
        self.max_orders = int(caps.get("max_orders_per_batch", 16))

    # -- per-batch state updates -----------------------------------------
    def apply_marks(self, marks):
        for mark in marks or []:
            coin = self.coins.get(mark.get("mint"))
            if coin is None:
                continue
            coin.vq = to_int(mark["virtual_quote_reserves"])
            coin.vt = to_int(mark["virtual_token_reserves"])
            coin.rq = to_int(mark["real_quote_reserves"])
            coin.rt = to_int(mark["real_token_reserves"])

    def apply_events(self, events, slot):
        coins = self.coins
        active = self.active
        for ev in events:
            kind = ev.get("event")
            mint = ev.get("mint")
            if mint is None:
                continue
            if kind == "CreateEvent":
                if mint not in coins:
                    coin = Coin(
                        mint, slot,
                        to_int(ev.get("virtual_quote_reserves", "0")),
                        to_int(ev.get("virtual_token_reserves", "0")),
                        0,
                        to_int(ev.get("real_token_reserves", "0")),
                    )
                    coins[mint] = coin
                    active.add(mint)
                continue
            if kind == "TradeEvent":
                coin = coins.get(mint)
                if coin is None:
                    # No CreateEvent seen (pruned, or replay started mid
                    # life): track from here; birth price is today's
                    # price, so the run-up filter will not fire on it.
                    coin = Coin(
                        mint, slot,
                        to_int(ev.get("virtual_quote_reserves", "0")),
                        to_int(ev.get("virtual_token_reserves", "0")),
                        to_int(ev.get("real_quote_reserves", "0")),
                        to_int(ev.get("real_token_reserves", "0")),
                    )
                    coins[mint] = coin
                coin.note_trade(
                    slot,
                    to_int(ev.get("virtual_quote_reserves", "0")),
                    to_int(ev.get("virtual_token_reserves", "0")),
                    to_int(ev.get("real_quote_reserves", "0")),
                    to_int(ev.get("real_token_reserves", "0")),
                    bool(ev.get("is_buy")),
                    to_int(ev.get("sol_amount", "0")),
                )
                if not coin.complete and mint not in self.entered:
                    active.add(mint)
                continue
            if kind == "CompleteEvent":
                coin = coins.get(mint)
                if coin is not None:
                    coin.complete = True
                    active.discard(mint)

    def apply_fills(self, fills, slot):
        for fill in fills or []:
            client_id = fill.get("client_id")
            self.pending_sell.pop(client_id, None)
            pending = self.pending_buy.pop(client_id, None)
            if pending is None:
                continue
            if fill.get("status") != "filled":
                continue
            mint, top_vq, top_vt = pending
            coin = self.coins.get(mint)
            if coin is None:
                continue
            # True cost basis from the fill when the harness reports it.
            tokens = fill.get("token_amount")
            quote = fill.get("quote_lamports")
            if tokens is not None and quote is not None:
                tok = to_int(tokens)
                quo = to_int(quote)
                if tok > 0 and quo > 0:
                    self.entries[mint] = Entry(quo, tok, slot, top_vq, top_vt)
                    self.entered.add(mint)
                    continue
            self.entries[mint] = Entry(coin.vq, coin.vt, slot, top_vq, top_vt)
            self.entered.add(mint)

    def sync_account(self, account):
        self.cash = to_int((account or {}).get("cash_lamports", self.cash))
        positions = {}
        for pos in (account or {}).get("positions") or []:
            positions[pos["mint"]] = to_int(pos["token_amount"])
        self.positions = positions
        # Drop entry records for closed positions; backfill any position
        # whose buy fill we missed with the current curve price.
        for mint in list(self.entries):
            if mint not in positions:
                del self.entries[mint]
        for client_id, mint in list(self.pending_sell.items()):
            if mint not in positions:
                del self.pending_sell[client_id]
        for mint in positions:
            if mint not in self.entries:
                coin = self.coins.get(mint)
                if coin is not None:
                    self.entries[mint] = Entry(
                        coin.vq, coin.vt, self.first_slot or 0,
                        coin.vq, coin.vt)

    # -- decisions ---------------------------------------------------------
    def marked_equity(self):
        equity = self.cash
        for mint, tokens in self.positions.items():
            coin = self.coins.get(mint)
            if coin is not None and coin.vt > 0:
                equity += tokens * coin.vq // coin.vt
            # Unknown price: count the position at zero (conservative).
        return equity

    def exit_orders(self, mint, slot):
        """Sell orders for one open position: [] or a full exit, or the
        half-size partial. Returns a list of (token_amount, reason)."""
        coin = self.coins.get(mint)
        entry = self.entries.get(mint)
        tokens = self.positions.get(mint, 0)
        if coin is None or entry is None or tokens <= 0:
            return []
        if coin.complete:
            return [(tokens, "complete")]
        if slot - coin.last_trade_slot > STALE_EXIT_SLOTS:
            return [(tokens, "stale")]
        # Track the peak price since entry for the trailing stop and the
        # drawdown exit, and whether it ever got warm (+5%).
        if coin.vq * entry.peak_vt > entry.peak_vq * coin.vt:
            entry.peak_vq = coin.vq
            entry.peak_vt = coin.vt
        if price_at_least(coin.vq, coin.vt, entry.basis_num, entry.basis_den,
                          COLD_NUM, COLD_DEN):
            entry.reached_cold = True
        max_hold = MAX_HOLD_SLOTS if entry.reached_cold else MAX_HOLD_SLOTS_COLD
        if slot - entry.slot >= max_hold:
            return [(tokens, "time")]
        if price_at_most(coin.vq, coin.vt, entry.basis_num, entry.basis_den,
                         STOP_LOSS_NUM, STOP_LOSS_DEN):
            return [(tokens, "stop_loss")]
        if price_at_most(coin.vq, coin.vt, entry.peak_vq, entry.peak_vt,
                         DRAWDOWN_NUM, DRAWDOWN_DEN):
            return [(tokens, "drawdown")]
        # Failed breakout: back below the range top it broke out of,
        # inside the fake-out window, while still up less than +5%.
        if (slot - entry.slot <= FAILED_BREAKOUT_SLOTS
                and price_at_most(coin.vq, coin.vt,
                                  entry.range_top_vq, entry.range_top_vt,
                                  100, 100)
                and not price_at_least(coin.vq, coin.vt,
                                       entry.basis_num, entry.basis_den,
                                       FAILED_BREAKOUT_GAIN_NUM,
                                       FAILED_BREAKOUT_GAIN_DEN)):
            return [(tokens, "failed_breakout")]
        # Trailing stop on the remainder, armed at +25%.
        if (price_at_least(entry.peak_vq, entry.peak_vt,
                           entry.basis_num, entry.basis_den,
                           TRAIL_ARM_NUM, TRAIL_ARM_DEN)
                and price_at_most(coin.vq, coin.vt,
                                  entry.basis_num, entry.basis_den,
                                  TRAIL_EXIT_NUM, TRAIL_EXIT_DEN)):
            return [(tokens, "trailing")]
        # Partial: sell half once at +20%.
        if (not entry.half_sold
                and price_at_least(coin.vq, coin.vt,
                                   entry.basis_num, entry.basis_den,
                                   PARTIAL_NUM, PARTIAL_DEN)):
            entry.half_sold = True
            return [(tokens // 2, "partial")]
        return []

    def entry_ok(self, coin, slot):
        """True when the coin is a coiled-spring breakout candidate."""
        if coin.complete or coin.mint in self.entered:
            return False
        if coin.mint in self.positions:
            return False
        age = slot - coin.birth_slot
        if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
            return False
        if slot - coin.last_trade_slot > RECENT_TRADE_SLOTS:
            return False
        if coin.n_trades < MIN_TRADES:
            return False
        if coin.vt <= 0 or coin.birth_vt <= 0:
            return False
        # The run-up happened before the coil, not during it.
        if not price_at_least(coin.vq, coin.vt, coin.birth_vq, coin.birth_vt,
                              RUNUP_NUM, RUNUP_DEN):
            return False
        if not price_at_most(coin.vq, coin.vt, coin.birth_vq, coin.birth_vt,
                             RUNUP_CAP_NUM, RUNUP_CAP_DEN):
            return False
        stats = coin.coil_stats(slot)
        if stats is None:
            return False
        top_vq, top_vt, low_vq, low_vt, width_ok, window = stats
        if not width_ok:
            return False
        # Price 600 slots ago (oldest snapshot in the window) already
        # >= 1.5x launch: the coil sits on top of the earlier run-up.
        old_vq, old_vt = window[0][1], window[0][2]
        if not price_at_least(old_vq, old_vt, coin.birth_vq, coin.birth_vt,
                              COIL_OLD_NUM, COIL_OLD_DEN):
            return False
        # Breakout: current price at least 1.06x above the range top.
        if not price_at_least(coin.vq, coin.vt, top_vq, top_vt,
                              BREAKOUT_NUM, BREAKOUT_DEN):
            return False
        # Fresh money: buy volume in the last 120 slots is at least 1.5x
        # the buy volume of the 120 slots before that, and >= 0.4 SOL.
        surge_buy, _, _ = coin.window_sums(slot, SURGE_WINDOW_SLOTS)
        prior_buy, _, _ = coin.window_sums(slot - SURGE_WINDOW_SLOTS,
                                           SURGE_WINDOW_SLOTS)
        if surge_buy < MIN_SURGE_BUY_LAMPORTS:
            return False
        if surge_buy * SURGE_DEN < prior_buy * SURGE_NUM:
            return False
        # Buyers dominate the whole coil window.
        coil_buy, coil_sell, coil_trades = coin.window_sums(
            slot, COIL_WINDOW_SLOTS)
        if coil_trades < MIN_TRADES_COIL:
            return False
        if coil_buy * DOM_DEN < coil_sell * DOM_NUM:
            return False
        if coin.rq < MIN_REAL_RESERVE_LAMPORTS:
            return False
        return True

    def coil_width_ok(self, coin, slot, num, den):
        """True when the coil range max/min <= num/den."""
        stats = coin.coil_stats(slot)
        if stats is None:
            return False
        top_vq, top_vt, low_vq, low_vt, _, _ = stats
        return top_vq * low_vt * den <= low_vq * top_vt * num

    def buy_size(self, coin, slot):
        """Lamports to spend: tighter coil -> bigger spring, capped by
        the harness rule of at most 1% of the mint's real SOL reserve."""
        if self.coil_width_ok(coin, slot, TIGHT_WIDTH_NUM, TIGHT_WIDTH_DEN):
            size = TIGHT_BUY_LAMPORTS
        elif self.coil_width_ok(coin, slot, MID_WIDTH_NUM, MID_WIDTH_DEN):
            size = MID_BUY_LAMPORTS
        else:
            size = LOOSE_BUY_LAMPORTS
        if self.marked_equity() < LOW_EQUITY_LAMPORTS:
            size //= 2
        allowed = coin.rq * self.max_order_bps // 10000
        if size > allowed * 9 // 10:
            size = allowed * 9 // 10
        if size > self.cash - CASH_RESERVE_LAMPORTS:
            size = self.cash - CASH_RESERVE_LAMPORTS
        if size < MIN_BUY_LAMPORTS:
            return 0
        return size

    def decide(self, seq, slot):
        orders = []
        # Exits first: a sell in this reply resolves before a buy in the
        # same reply, so the freed position slot is usable.
        sells = 0
        selling = set(self.pending_sell.values())
        for mint in sorted(self.positions):
            tokens = self.positions[mint]
            if tokens <= 0:
                continue
            if mint in selling:
                continue  # an exit order is already in flight for it
            for amount, reason in self.exit_orders(mint, slot):
                if amount <= 0:
                    continue
                self.order_seq += 1
                client_id = "s%06d" % self.order_seq
                self.pending_sell[client_id] = mint
                orders.append({
                    "side": "sell",
                    "client_id": client_id,
                    "mint": mint,
                    "token_amount": str(amount),
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
                if reason in ("stop_loss", "failed_breakout"):
                    # A loss exit pauses new entries for a while.
                    self.loss_pause_until = slot + LOSS_PAUSE_SLOTS
                if amount >= tokens:
                    sells += 1
        # Entries, only while the risk brakes are off.
        open_now = len(self.positions) - sells
        paused = (self.loss_pause_until is not None
                  and slot < self.loss_pause_until)
        if (not paused
                and self.marked_equity() >= EQUITY_BRAKE_LAMPORTS
                and open_now < self.max_open_positions
                and len(orders) < self.max_orders):
            for mint in sorted(self.active):
                if len(orders) >= self.max_orders:
                    break
                if open_now >= self.max_open_positions:
                    break
                coin = self.coins.get(mint)
                if coin is None:
                    self.active.discard(mint)
                    continue
                if (coin.complete or mint in self.entered
                        or mint in self.positions):
                    self.active.discard(mint)
                    continue
                if slot - coin.birth_slot > MAX_AGE_SLOTS:
                    self.active.discard(mint)
                    continue
                if slot - coin.last_trade_slot > RECENT_TRADE_SLOTS:
                    self.active.discard(mint)
                    continue
                if not self.entry_ok(coin, slot):
                    continue
                size = self.buy_size(coin, slot)
                if size <= 0:
                    continue
                stats = coin.coil_stats(slot)
                top_vq, top_vt = stats[0], stats[1]
                self.order_seq += 1
                client_id = "b%06d" % self.order_seq
                self.pending_buy[client_id] = (mint, top_vq, top_vt)
                self.entered.add(mint)
                orders.append({
                    "side": "buy",
                    "client_id": client_id,
                    "mint": mint,
                    "quote_lamports": str(size),
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                })
                open_now += 1
                break  # at most 1 new buy per batch
        return {"type": "reply", "seq": seq, "orders": orders}

    # -- main loop ---------------------------------------------------------
    def run(self, instream, outstream):
        write = outstream.write
        for line in instream:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            mtype = msg.get("type")
            if mtype == "hello":
                self.on_hello(msg)
            elif mtype == "batch":
                slot = int(msg.get("slot", 0))
                if self.first_slot is None:
                    self.first_slot = slot
                self.apply_fills(msg.get("fills"), slot)
                self.apply_marks(msg.get("marks"))
                self.apply_events(msg.get("events") or [], slot)
                self.sync_account(msg.get("account"))
                reply = self.decide(int(msg.get("seq", 0)), slot)
                write(json.dumps(reply, separators=(",", ":")))
                write("\n")
                outstream.flush()
            elif mtype == "done":
                break
            # Unknown message types are ignored, never crash the run.


def main():
    bot = Bot()
    bot.run(sys.stdin, sys.stdout)
    sys.stderr.write("pumpfun-6h-paper-sprint-v5: run finished\n")


if __name__ == "__main__":
    main()

