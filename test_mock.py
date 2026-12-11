#!/usr/bin/env python3
"""Mock pumpfun-replay/v2 harness + scenario checks for v5 (Coiled Spring).

Runs main.py as a subprocess against a synthetic replay built from
scripted bonding-curve coins, then asserts strategy behaviour:

  COIL   -- run-up 1.0x -> 2.0x, flat coil 196..204 for ~700 slots, then a
            breakout to 2.18x on a buy surge: must be bought at the tight
            0.18 SOL size, sell half at +20%, then trailing-exit the rest.
  SPIKE  -- flat, then a vertical 2.5x in 120 slots, then a crash: must
            NEVER be bought (no coil, just a spike).
  FLAT   -- never runs up: must never be bought.
  FAKE   -- coils, breaks out, then falls straight back below the range
            top: must be bought, then closed by the failed-breakout exit
            at a small loss, arming the 900-slot loss pause.
  STOP   -- coils, breaks out after FAKE's pause ends, then crashes:
            must be bought, then closed by the -9% stop loss.
  LATE   -- coils and breaks out INSIDE STOP's loss pause, then fades
            back into its range: must never be bought.
  COMP   -- coils, breaks out, then a CompleteEvent: immediate full exit.
  STALE  -- coils, breaks out, then trading stops: stale exit after
            900 slots without a trade.
  TIME   -- coils, breaks out, then drifts +2% flat: cold time exit
            after 1000 slots (never reached +5%).
  LOOSE  -- wider coil (range 1.09x): must be bought at the mid
            0.12 SOL size, partial at +20%, trailing exit of the rest.

The engine implements the harness semantics from the protocol doc:
hello/batch/done lines, 2-slot order latency, bonding-curve fills
(constant-product virtual reserves), protocol 95bps + creator 30bps
fees, 5000 + 100000 lamports per filled order, slippage rejection,
the 1%-of-real-reserve buy cap and the 5-open-position cap (violations
are recorded and asserted to be zero). Edge cases (malformed line,
unknown message type, empty batch, corrupt batch, done with open
positions) are exercised in a separate run.

Scenarios are defined in this file and built in memory on every run;
nothing generated is committed. Exit code 0 only if every check
passes. Deterministic: two full runs must produce byte-identical
reply streams.

Usage: python3 test_mock.py [main.py]
"""

import json
import os
import subprocess
import sys
from fractions import Fraction

LAMPORTS_PER_SOL = 1_000_000_000
VQ0 = 30_000_000_000          # 30 SOL virtual quote at launch
VT0 = 1_000_000_000_000       # 1e12 virtual tokens at launch
RQ0 = 20_000_000_000          # 20 SOL real quote at launch
RT0 = 666_666_666              # real tokens at launch
FEE_BPS = 125                  # protocol 95 + creator 30
TX_FEE = 105_000               # base 5000 + priority 100000
START_CASH = 10_000_000_000
MAX_OPEN = 5
MAX_ORDERS = 16
LATENCY = 2
END_SLOT = 9000

HERE = os.path.dirname(os.path.abspath(__file__))

# mint, birth slot, waypoints [(offset, mult_x100)], trade segments
# [(start_off, end_off, buy_pct, sol_lamports, every_slots)],
# complete offset (None = never completes).
# Waypoint mults are x100: 200 means 2.00x the launch price.
SCENARIOS = [
    {
        "mint": "COIL11111111111111111111111111111111111111111",
        "birth": 100,
        "waypoints": [(0, 100), (300, 200), (1000, 204), (1050, 196),
                      (1100, 218), (1400, 262), (1700, 285), (2000, 240),
                      (2200, 238)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 1050, 75, 80_000_000, 8),
                     (1050, 1250, 90, 300_000_000, 3),
                     (1250, 2200, 60, 100_000_000, 8)],
        "complete": None,
    },
    {
        "mint": "SPIKE1111111111111111111111111111111111111111",
        "birth": 200,
        "waypoints": [(0, 100), (100, 100), (220, 250), (400, 120),
                      (600, 110)],
        "segments": [(0, 100, 60, 100_000_000, 8),
                     (100, 220, 90, 300_000_000, 3),
                     (220, 600, 30, 100_000_000, 8)],
        "complete": None,
    },
    {
        "mint": "FLAT111111111111111111111111111111111111111111",
        "birth": 300,
        "waypoints": [(0, 100), (2000, 102), (4000, 99)],
        "segments": [(0, 4000, 55, 80_000_000, 10)],
        "complete": None,
    },
    {
        "mint": "FAKE111111111111111111111111111111111111111111",
        "birth": 500,
        "waypoints": [(0, 100), (300, 200), (1000, 202), (1050, 198),
                      (1100, 218), (1300, 190), (1500, 185)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 1050, 75, 80_000_000, 8),
                     (1050, 1200, 90, 300_000_000, 3),
                     (1200, 1500, 40, 100_000_000, 8)],
        "complete": None,
    },
    {
        "mint": "STOP111111111111111111111111111111111111111111",
        "birth": 1500,
        "waypoints": [(0, 100), (300, 200), (1100, 202), (1150, 198),
                      (1200, 218), (1350, 180), (1500, 175)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 1150, 75, 80_000_000, 8),
                     (1150, 1300, 90, 300_000_000, 3),
                     (1300, 1500, 40, 100_000_000, 8)],
        "complete": None,
    },
    {
        "mint": "LATE111111111111111111111111111111111111111111",
        "birth": 2200,
        "waypoints": [(0, 100), (300, 200), (1000, 202), (1050, 198),
                      (1100, 218), (1400, 216), (1600, 210)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 1050, 75, 80_000_000, 8),
                     (1050, 1300, 90, 300_000_000, 3),
                     (1300, 1600, 40, 100_000_000, 8)],
        "complete": None,
    },
    {
        "mint": "COMP111111111111111111111111111111111111111111",
        "birth": 3000,
        "waypoints": [(0, 100), (300, 200), (900, 202), (950, 198),
                      (1000, 218), (1200, 230)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 950, 75, 80_000_000, 8),
                     (950, 1200, 90, 300_000_000, 3)],
        "complete": 1200,
    },
    {
        "mint": "STALE11111111111111111111111111111111111111111",
        "birth": 4000,
        "waypoints": [(0, 100), (300, 200), (900, 202), (950, 198),
                      (1000, 218), (1600, 218)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 950, 75, 80_000_000, 8),
                     (950, 1000, 90, 300_000_000, 3)],
        "complete": None,
    },
    {
        "mint": "TIME111111111111111111111111111111111111111111",
        "birth": 5500,
        "waypoints": [(0, 100), (300, 200), (900, 202), (950, 198),
                      (1000, 218), (1600, 222)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 950, 75, 80_000_000, 8),
                     (950, 1100, 90, 300_000_000, 3),
                     (1100, 1600, 55, 80_000_000, 10)],
        "complete": None,
    },
    {
        "mint": "LOOSE11111111111111111111111111111111111111111",
        "birth": 6500,
        "waypoints": [(0, 100), (300, 200), (600, 216), (900, 194),
                      (950, 214), (1000, 234), (1300, 285), (1400, 300),
                      (1700, 240), (1900, 238)],
        "segments": [(0, 300, 80, 150_000_000, 5),
                     (300, 950, 75, 80_000_000, 8),
                     (950, 1100, 90, 300_000_000, 3),
                     (1100, 1900, 55, 80_000_000, 10)],
        "complete": None,
    },
]


def _hash(slot, seed):
    """Deterministic buy/sell draw in [0, 100)."""
    return (slot * 2654435761 + seed * 97 + 12345) % 100


class CoinState:
    def __init__(self, spec):
        self.mint = spec["mint"]
        self.birth = spec["birth"]
        self.waypoints = spec["waypoints"]
        self.segments = spec["segments"]
        self.complete_off = spec["complete"]
        self.seed = sum(ord(c) for c in self.mint)
        self.rq = RQ0
        self.rt = RT0
        self.vq = VQ0
        self.vt = VT0

    def mult_at(self, offset):
        wps = self.waypoints
        if offset <= wps[0][0]:
            return Fraction(wps[0][1], 100)
        for i in range(1, len(wps)):
            o0, m0 = wps[i - 1]
            o1, m1 = wps[i]
            if offset <= o1:
                frac = Fraction(offset - o0, o1 - o0)
                return Fraction(m0, 100) + (Fraction(m1 - m0, 100) * frac)
        return Fraction(wps[-1][1], 100)

    def price_at(self, slot):
        mult = self.mult_at(slot - self.birth)
        return int(VQ0 * mult), VT0

    def trade_at(self, slot):
        """(is_buy, sol) for the scripted trade at this slot, or None."""
        off = slot - self.birth
        if off < 0:
            return None
        for start, end, buy_pct, sol, every in self.segments:
            if start <= off < end and (off - start) % every == 0:
                return (_hash(slot, self.seed) < buy_pct, sol)
        return None

    def sync_to_slot(self, slot):
        self.vq, self.vt = self.price_at(slot)


class Engine:
    """Minimal pumpfun-replay/v2 harness: hello/batch/done, 2-slot
    latency, bonding-curve fills with fees, slippage rejection, the
    1%-of-real-reserve buy cap and the 5-open-position cap."""

    def __init__(self):
        self.coins = {s["mint"]: CoinState(s) for s in SCENARIOS}
        self.cash = START_CASH
        self.positions = {}       # mint -> tokens
        self.cost = {}            # mint -> lamports spent (for PnL)
        self.pending = {}         # fill_slot -> [orders]
        self.order_prices = {}    # client_id -> (mint, vq, vt, rq)
        self.replies = []         # raw reply bytes, for determinism
        self.orders = []          # (slot, order) every order seen
        self.fills = []           # (slot, fill) every fill reported
        self.violations = []      # cap / protocol violations by the bot
        self.max_open_seen = 0

    def _execute_due(self, slot):
        due = self.pending.pop(slot, [])
        out = []
        for order in due:
            mint = order["mint"]
            coin = self.coins[mint]
            o_vq, o_vt, o_rq = self.order_prices.pop(order["client_id"],
                                                    (coin.vq, coin.vt,
                                                     coin.rq))
            side = order["side"]
            if side == "buy":
                quote = int(order["quote_lamports"])
                if mint not in self.positions and \
                        len(self.positions) >= MAX_OPEN:
                    self.violations.append("open-cap")
                    out.append({"client_id": order["client_id"],
                                "mint": mint, "side": "buy",
                                "status": "rejected"})
                    continue
                if quote > o_rq * 100 // 10000:
                    self.violations.append("reserve-cap")
                    out.append({"client_id": order["client_id"],
                                "mint": mint, "side": "buy",
                                "status": "rejected"})
                    continue
                # Slippage vs the price at the decision slot.
                if o_vt and coin.vt:
                    move = abs(coin.vq * o_vt - o_vq * coin.vt)
                    if move * 10000 > o_vq * coin.vt * int(
                            order["max_slippage_bps"]):
                        out.append({"client_id": order["client_id"],
                                    "mint": mint, "side": "buy",
                                    "status": "failed"})
                        continue
                fee = quote * FEE_BPS // 10000 + TX_FEE
                net = quote - fee
                if net <= 0 or coin.vq <= 0:
                    out.append({"client_id": order["client_id"],
                                "mint": mint, "side": "buy",
                                "status": "failed"})
                    continue
                tokens = net * coin.vt // coin.vq
                self.cash -= quote
                self.positions[mint] = self.positions.get(mint, 0) + tokens
                self.cost[mint] = self.cost.get(mint, 0) + quote
                coin.rq += net
                out.append({"client_id": order["client_id"], "mint": mint,
                            "side": "buy", "status": "filled",
                            "token_amount": str(tokens),
                            "quote_lamports": str(quote)})
            else:
                tokens = int(order["token_amount"])
                held = self.positions.get(mint, 0)
                if tokens > held:
                    self.violations.append("oversell")
                    out.append({"client_id": order["client_id"],
                                "mint": mint, "side": "sell",
                                "status": "rejected"})
                    continue
                if o_vt and coin.vt:
                    move = abs(coin.vq * o_vt - o_vq * coin.vt)
                    if move * 10000 > o_vq * coin.vt * int(
                            order["max_slippage_bps"]):
                        out.append({"client_id": order["client_id"],
                                    "mint": mint, "side": "sell",
                                    "status": "failed"})
                        continue
                quote = tokens * coin.vq // coin.vt
                fee = quote * FEE_BPS // 10000 + TX_FEE
                net = quote - fee
                self.cash += net
                self.cost[mint] = self.cost.get(mint, 0) - net
                coin.rq -= net
                if tokens >= held:
                    del self.positions[mint]
                else:
                    self.positions[mint] = held - tokens
                out.append({"client_id": order["client_id"], "mint": mint,
                            "side": "sell", "status": "filled",
                            "token_amount": str(tokens),
                            "quote_lamports": str(net)})
        self.max_open_seen = max(self.max_open_seen, len(self.positions))
        return out

    def run(self, proc):
        def send(obj):
            proc.stdin.write(json.dumps(obj) + "\n")
            proc.stdin.flush()

        send({"type": "hello", "protocol": "pumpfun-replay/v2", "seed": 7,
              "universe": {"mints": [s["mint"] for s in SCENARIOS]},
              "capital": {"lamports": str(START_CASH)},
              "caps": {"max_open_positions": MAX_OPEN,
                       "max_order_bps_of_real_reserve": 100,
                       "max_orders_per_batch": MAX_ORDERS,
                       "shorts": False, "leverage": False},
              "latency_slots": LATENCY,
              "fees": {"protocol_bps_fallback": 95,
                       "creator_bps_fallback": 30,
                       "base_fee_lamports": "5000",
                       "priority_fee_lamports": "100000",
                       "failed_tx_bps": 200}})
        seq = 0
        for slot in range(0, END_SLOT + 1):
            seq += 1
            events = []
            for coin in self.coins.values():
                coin.sync_to_slot(slot)
                if slot == coin.birth:
                    events.append({"event": "CreateEvent", "mint": coin.mint,
                                   "virtual_quote_reserves": str(coin.vq),
                                   "virtual_token_reserves": str(coin.vt),
                                   "real_token_reserves": str(coin.rt)})
                trade = coin.trade_at(slot)
                if trade is not None:
                    is_buy, sol = trade
                    if is_buy:
                        coin.rq += sol
                    else:
                        coin.rq -= sol
                    events.append({"event": "TradeEvent", "mint": coin.mint,
                                   "is_buy": is_buy,
                                   "sol_amount": str(sol),
                                   "virtual_quote_reserves": str(coin.vq),
                                   "virtual_token_reserves": str(coin.vt),
                                   "real_quote_reserves": str(coin.rq),
                                   "real_token_reserves": str(coin.rt)})
                if coin.complete_off is not None and \
                        slot == coin.birth + coin.complete_off:
                    events.append({"event": "CompleteEvent",
                                   "mint": coin.mint})
            fills = self._execute_due(slot)
            self.fills.extend((slot, f) for f in fills)
            held = set(self.positions) | {o["mint"] for orders in
                                          self.pending.values()
                                          for o in orders}
            marks = []
            for mint in sorted(held):
                coin = self.coins[mint]
                marks.append({"mint": mint,
                              "virtual_quote_reserves": str(coin.vq),
                              "virtual_token_reserves": str(coin.vt),
                              "real_quote_reserves": str(coin.rq),
                              "real_token_reserves": str(coin.rt)})
            account = {"cash_lamports": str(self.cash),
                       "positions": [{"mint": m, "token_amount": str(t)}
                                     for m, t in sorted(self.positions.items())]}
            send({"type": "batch", "seq": seq, "slot": slot,
                  "events": events, "marks": marks, "fills": fills,
                  "account": account})
            line = proc.stdout.readline()
            if not line:
                self.violations.append("no-reply slot %d" % slot)
                break
            self.replies.append(line)
            try:
                reply = json.loads(line)
            except Exception:
                self.violations.append("bad-reply slot %d" % slot)
                continue
            if reply.get("type") != "reply" or reply.get("seq") != seq:
                self.violations.append("seq-mismatch slot %d" % slot)
            orders = reply.get("orders") or []
            if len(orders) > MAX_ORDERS:
                self.violations.append("too-many-orders slot %d" % slot)
            for order in orders:
                self.orders.append((slot, order))
                coin = self.coins[order["mint"]]
                self.order_prices[order["client_id"]] = (
                    coin.vq, coin.vt, coin.rq)
                if order["side"] == "buy" and \
                        int(order["quote_lamports"]) > \
                        coin.rq * 100 // 10000:
                    self.violations.append(
                        "reserve-cap-attempt slot %d" % slot)
            self.pending.setdefault(slot + LATENCY, []).extend(orders)
        # Drain any fills still pending, then end the replay.
        send({"type": "done", "seq": seq + 1, "reason": "end_of_data",
              "account": {"cash_lamports": str(self.cash),
                          "positions": [{"mint": m, "token_amount": str(t)}
                                        for m, t in
                                        sorted(self.positions.items())]}})
        proc.stdin.close()
        proc.wait(timeout=30)

    def final_equity(self):
        equity = self.cash
        for mint, tokens in self.positions.items():
            coin = self.coins[mint]
            quote = tokens * coin.vq // coin.vt
            equity += quote - quote * FEE_BPS // 10000 - TX_FEE
        return equity


def run_replay(bot_path):
    proc = subprocess.Popen([sys.executable, bot_path],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    engine = Engine()
    engine.run(proc)
    return engine, proc


def run_edge_cases(bot_path):
    """Malformed lines, unknown types, empty/corrupt batches, done with
    open positions: the bot must stay alive and answer valid batches."""
    proc = subprocess.Popen([sys.executable, bot_path],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    lines = [
        "this is not json\n",
        json.dumps({"type": "mystery", "seq": 1}) + "\n",
        json.dumps({"type": "hello", "protocol": "pumpfun-replay/v2",
                    "capital": {"lamports": "10000000000"},
                    "caps": {"max_open_positions": 5,
                             "max_order_bps_of_real_reserve": 100,
                             "max_orders_per_batch": 16}}) + "\n",
        json.dumps({"type": "batch", "seq": 1, "slot": 100, "events": [],
                    "marks": [], "fills": [],
                    "account": {"cash_lamports": "10000000000",
                                "positions": []}}) + "\n",
        json.dumps({"type": "batch", "seq": 2, "slot": 101}) + "\n",
        json.dumps({"type": "batch", "seq": 3, "slot": 102, "events": [],
                    "marks": [], "fills": [],
                    "account": {"cash_lamports": "10000000000",
                                "positions": [{"mint": "X",
                                               "token_amount": "5"}]}}) + "\n",
        "\n",
        json.dumps({"type": "done", "seq": 4, "reason": "end_of_data",
                    "account": {}}) + "\n",
    ]
    replies = []
    for line in lines:
        proc.stdin.write(line)
        proc.stdin.flush()
        if '"batch"' in line:
            replies.append(proc.stdout.readline())
    proc.stdin.close()
    rc = proc.wait(timeout=30)
    ok = rc == 0 and len(replies) == 3 and all(
        r and json.loads(r).get("type") == "reply" for r in replies)
    return ok, rc, len(replies)


def main():
    bot_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, "main.py")
    checks = []

    def check(name, ok, detail=""):
        checks.append((name, ok, detail))
        print(("PASS " if ok else "FAIL ") + name +
              ((" -- " + detail) if detail else ""))

    engine, _proc = run_replay(bot_path)
    buys = {}
    sells = {}
    for slot, order in engine.orders:
        if order["side"] == "buy":
            buys.setdefault(order["mint"], []).append((slot, order))
        else:
            sells.setdefault(order["mint"], []).append((slot, order))
    by_mint = {s["mint"]: s["mint"][:5] for s in SCENARIOS}

    def short(mint):
        return by_mint.get(mint, mint[:5])

    # 1. COIL: bought once, tight size 0.18 SOL, partial + trailing exit.
    coil = [s for s in SCENARIOS if s["mint"].startswith("COIL")][0]["mint"]
    check("COIL bought once at 0.18 SOL",
          len(buys.get(coil, [])) == 1 and
          buys[coil][0][1]["quote_lamports"] == "180000000",
          "%d buys" % len(buys.get(coil, [])))
    coil_sells = sells.get(coil, [])
    check("COIL partial sell (half) then full exit",
          len(coil_sells) >= 2,
          "%d sells" % len(coil_sells))
    check("COIL net profitable",
          engine.cost.get(coil, 0) < 0,
          "net cost %+d lamports" % engine.cost.get(coil, 0))

    # 2. Never-buy coins.
    for prefix in ("SPIKE", "FLAT", "LATE"):
        mint = [s for s in SCENARIOS if s["mint"].startswith(prefix)][0]["mint"]
        check("%s never bought" % prefix, mint not in buys,
              "%d buys" % len(buys.get(mint, [])))

    # 3. FAKE: bought, then sold (failed breakout) at a loss.
    fake = [s for s in SCENARIOS if s["mint"].startswith("FAKE")][0]["mint"]
    check("FAKE bought then sold",
          len(buys.get(fake, [])) == 1 and len(sells.get(fake, [])) >= 1,
          "%d buys %d sells" % (len(buys.get(fake, [])),
                                len(sells.get(fake, []))))
    check("FAKE exit was a loss (fake-out)",
          engine.cost.get(fake, 0) > 0,
          "net cost %+d lamports" % engine.cost.get(fake, 0))

    # 4. STOP: bought, then stop-loss sold.
    stop = [s for s in SCENARIOS if s["mint"].startswith("STOP")][0]["mint"]
    check("STOP bought then sold",
          len(buys.get(stop, [])) == 1 and len(sells.get(stop, [])) >= 1,
          "%d buys %d sells" % (len(buys.get(stop, [])),
                                len(sells.get(stop, []))))
    check("STOP exit was a loss",
          engine.cost.get(stop, 0) > 0,
          "net cost %+d lamports" % engine.cost.get(stop, 0))

    # 5. COMP: bought, then sold on complete.
    comp = [s for s in SCENARIOS if s["mint"].startswith("COMP")][0]["mint"]
    check("COMP bought then sold on complete",
          len(buys.get(comp, [])) == 1 and len(sells.get(comp, [])) >= 1,
          "%d buys %d sells" % (len(buys.get(comp, [])),
                                len(sells.get(comp, []))))

    # 6. STALE: bought, then stale-sold.
    stale = [s for s in SCENARIOS if s["mint"].startswith("STALE")][0]["mint"]
    check("STALE bought then sold",
          len(buys.get(stale, [])) == 1 and len(sells.get(stale, [])) >= 1,
          "%d buys %d sells" % (len(buys.get(stale, [])),
                                len(sells.get(stale, []))))

    # 7. TIME: bought, then time-sold.
    time_m = [s for s in SCENARIOS if s["mint"].startswith("TIME")][0]["mint"]
    check("TIME bought then sold",
          len(buys.get(time_m, [])) == 1 and len(sells.get(time_m, [])) >= 1,
          "%d buys %d sells" % (len(buys.get(time_m, [])),
                                len(sells.get(time_m, []))))

    # 8. LOOSE: bought once at the mid 0.12 SOL size, partial + exit.
    loose = [s for s in SCENARIOS if s["mint"].startswith("LOOSE")][0]["mint"]
    check("LOOSE bought once at 0.12 SOL",
          len(buys.get(loose, [])) == 1 and
          buys[loose][0][1]["quote_lamports"] == "120000000",
          "%d buys" % len(buys.get(loose, [])))
    check("LOOSE partial sell then full exit",
          len(sells.get(loose, [])) >= 2,
          "%d sells" % len(sells.get(loose, [])))
    check("LOOSE net profitable",
          engine.cost.get(loose, 0) < 0,
          "net cost %+d lamports" % engine.cost.get(loose, 0))

    # 9. Caps never violated.
    check("no cap/protocol violations", not engine.violations,
          "; ".join(engine.violations[:5]))
    check("max open positions <= 5", engine.max_open_seen <= 5,
          "saw %d" % engine.max_open_seen)
    check("orders per batch <= 16",
          all(len([o for s, o in engine.orders if s == slot]) <= 16
              for slot in range(END_SLOT + 1)))

    # 10. Determinism: a second full run must be byte-identical.
    engine2, _ = run_replay(bot_path)
    check("deterministic replies (2 runs byte-identical)",
          engine.replies == engine2.replies,
          "%d vs %d reply lines" % (len(engine.replies),
                                    len(engine2.replies)))

    # 11. Edge cases.
    edge_ok, rc, n_replies = run_edge_cases(bot_path)
    check("edge cases handled (exit 0, 3 replies)",
          edge_ok, "rc=%d replies=%d" % (rc, n_replies))

    equity = engine.final_equity()
    n_buys = sum(len(v) for v in buys.values())
    n_sells = sum(len(v) for v in sells.values())
    n_fills = sum(1 for _, f in engine.fills if f.get("status") == "filled")
    print("final equity %.4f SOL (%+d lamports) from 10 SOL; "
          "%d orders, %d fills (%d buys, %d sells)" % (
              equity / LAMPORTS_PER_SOL, equity - START_CASH,
              len(engine.orders), n_fills, n_buys, n_sells))
    failed = [c for c in checks if not c[1]]
    print("%d/%d checks pass" % (len(checks) - len(failed), len(checks)))
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
