"""BTC scalp bot for make.fun btc-race-4h-20261202-1000.

One asset (CBBTC), one-minute bars, orders fill at the next bar's open.
The bot stays mostly in cash and only trades two patterns it can see
coming, because a plain buy-and-hold loses money on a falling window and
every small round trip pays about 13 bps in fees, slippage and impact:

1. Sharp-drop rebound. When the close has fallen 42 bps or more over the
   last five bars, the price tends to snap back over the next few bars, so
   the bot buys 60% of its cash and rides the bounce with a 20 bps trailing
   stop, a 20 bps hard stop and a 12-bar maximum hold.

2. Ladder grid. The bot keeps a reference price (its last trade). Each
   time the close drops 25 bps below that reference it buys one $200
   slice, up to three slices, and sells a slice when the close falls
   15 bps below the highest close since that slice was bought, so a slice
   rides a rally instead of being sold at a fixed target.

3. Trade-count guard. The race window needs at least 20 filled trades.
   From the 150th scored bar on, while fewer than 22 trades have filled,
   the bot flips one $150 slice every second bar (buy, then sell, then
   buy again) until the count is reached.

Everything is deterministic: no clock, no randomness, no network, no
files outside the repository. All decisions use only closes and fills
the harness has already sent. Each reply carries at most one buy: two
fills at one open share the pool, so a second buy would pay for the
first buy's push.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000

# --- sharp-drop rebound ---
DROP_BARS = 5            # look back this many bars for the drop
DROP_BPS = 42            # buy when the 5-bar return is at or below -42 bps
SHARP_FRACTION = 60      # buy with this percent of cash (whole percent)
SHARP_TRAIL_BPS = 20     # sell on a 20 bps pullback from the peak since entry
SHARP_STOP_BPS = 20      # hard stop 20 bps under the entry price
SHARP_MAX_HOLD = 12      # sell at the latest after 12 bars held
SHARP_COOLDOWN = 5       # wait 5 bars after a sharp fill before re-entering

# --- ladder grid ---
GRID_STEP_BPS = 25       # buy a slice each 25 bps the close falls below the anchor
GRID_SLICE_USD = 200     # one slice is $200 (stays above the $100 sell minimum)
GRID_TRAIL_BPS = 15      # sell a slice 15 bps below its peak since bought
GRID_MAX_SLICES = 3      # at most three grid slices open at once

# --- trade-count guard ---
GUARD_FROM_BAR = 150     # start flipping from the 150th scored bar
GUARD_EVERY = 2          # flip every second bar
GUARD_TARGET = 22        # stop once 22 trades have filled
GUARD_SLICE_USD = 150

MAX_SLIPPAGE_BPS = 100   # far above any normal 1-minute close-to-open move
WHOLE_USD = 1_000_000    # quote units per USDC


def _bps_below(price, bps):
    """price * (1 - bps / 10000), integer math, rounded down."""
    return price * (BPS - bps) // BPS


class ScalpBot:
    """Keeps the books the harness does not: closes, slices, fills."""

    def __init__(self, state):
        hello = state.hello
        self.cash_start = int(hello["capital"]["quote_units"])
        self.min_notional = int(
            hello.get("fees", {}).get("min_notional_quote_units", 100 * WHOLE_USD)
        )
        self.closes = []
        self.anchor = None
        self.slices = {}        # buy client id -> slice dict
        self.exiting = set()    # buy client ids with a sell already sent
        self.pending_buy = {}   # buy client id -> kind ("sharp"/"grid"/"guard")
        self.pending_sell = {}  # sell client id -> buy client id it closes
        self.fills = 0          # filled orders so far (flatten excluded)
        self.last_sharp_seq = -10 ** 9
        self.scored = -1        # scored bars seen (warm-up bars do not count)
        self._next_id = 1

    def _new_id(self, kind):
        cid = "%s%d" % (kind, self._next_id)
        self._next_id += 1
        return cid

    def _apply_fills(self, batch):
        """Fold this batch's fills into the books before deciding."""
        # The fills in this batch filled at this batch's bar open; a grid
        # slice sold here moves the ladder anchor to that open.
        fill_open = None
        for bar in batch.get("bars", []):
            if bar.get("symbol") == SYMBOL:
                fill_open = int(bar["o"])
                break
        for fill in batch.get("fills", []):
            cid = fill.get("client_id", "")
            if cid.startswith("_"):
                continue  # the harness's own closes, never ours
            if fill.get("status") != "filled":
                # Rejected: forget the pending mapping; a slice whose sell
                # was refused stays open and stops counting as exiting.
                self.pending_buy.pop(cid, None)
                buy_cid = self.pending_sell.pop(cid, None)
                if buy_cid is not None:
                    self.exiting.discard(buy_cid)
                continue
            self.fills += 1
            side = fill.get("side")
            if side == "buy":
                kind = self.pending_buy.pop(cid, None)
                if kind is None:
                    continue
                price = int(fill["price"])
                self.slices[cid] = {
                    "kind": kind,
                    "qty": int(fill["qty"]),
                    "buy_px": price,
                    "peak": price,
                    "held": 0,
                }
                if kind == "sharp":
                    self.last_sharp_seq = batch["seq"]
                elif kind == "grid":
                    self.anchor = price
            elif side == "sell":
                buy_cid = self.pending_sell.pop(cid, None)
                if buy_cid is not None:
                    self.exiting.discard(buy_cid)
                    gone = self.slices.pop(buy_cid, None)
                    if gone is not None and gone["kind"] == "grid" and fill_open is not None:
                        self.anchor = fill_open

    def _buy(self, orders, cash_left, kind, notional):
        """Append a buy if it fits the cash left and the minimum size."""
        if notional < self.min_notional or notional > cash_left:
            return cash_left
        cid = self._new_id(kind[0])
        self.pending_buy[cid] = kind
        orders.append(
            {
                "side": "buy",
                "client_id": cid,
                "symbol": SYMBOL,
                "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }
        )
        return cash_left - notional

    def _sell(self, orders, buy_cid):
        """Append a sell of one whole slice, if it is worth selling."""
        sl = self.slices.get(buy_cid)
        if sl is None or sl["qty"] <= 0 or buy_cid in self.exiting:
            return
        cid = self._new_id("x")
        self.pending_sell[cid] = buy_cid
        self.exiting.add(buy_cid)
        orders.append(
            {
                "side": "sell",
                "client_id": cid,
                "symbol": SYMBOL,
                "qty": sl["qty"],
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }
        )

    def decide(self, state):
        """One reply's orders for the bar that just closed."""
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.scored += 1
        self.closes.append(close)
        if self.anchor is None:
            self.anchor = close

        orders = []
        cash_left = state.cash
        seq = state.seq
        # At most one buy per reply: two fills at one open share the pool,
        # so a second buy would pay for the first buy's push. Sells are
        # not limited: delaying an exit costs more than the small extra
        # impact a second sell pays. Priority for the one buy: sharp,
        # then grid, then guard.
        n_buy = 0

        # --- 1. sharp-drop rebound: manage the open position, or enter ---
        # A slice with a sell already sent still counts as holding: no
        # re-entry until its fill lands.
        sharp_cid = None
        any_sharp = False
        for cid, sl in self.slices.items():
            if sl["kind"] == "sharp":
                any_sharp = True
                if cid not in self.exiting:
                    sharp_cid = cid
                break
        if sharp_cid is not None:
            sl = self.slices[sharp_cid]
            if close > sl["peak"]:
                sl["peak"] = close
            sl["held"] += 1
            if (
                close <= _bps_below(sl["peak"], SHARP_TRAIL_BPS)
                or close <= _bps_below(sl["buy_px"], SHARP_STOP_BPS)
                or sl["held"] >= SHARP_MAX_HOLD
            ):
                self._sell(orders, sharp_cid)
        elif not any_sharp and (
            len(self.closes) > DROP_BARS
            and seq - self.last_sharp_seq >= SHARP_COOLDOWN
        ):
            five_ago = self.closes[-1 - DROP_BARS]
            if (close - five_ago) * BPS <= -DROP_BPS * five_ago:
                notional = cash_left * SHARP_FRACTION // 100 // WHOLE_USD * WHOLE_USD
                if n_buy == 0:
                    before = cash_left
                    cash_left = self._buy(orders, cash_left, "sharp", notional)
                    if cash_left < before:
                        n_buy += 1

        # --- 2. ladder grid: sell slices that retraced, buy the next dip ---
        for cid in list(self.slices):
            sl = self.slices[cid]
            if sl["kind"] != "grid" or cid in self.exiting:
                continue
            if close > sl["peak"]:
                sl["peak"] = close
            if close <= _bps_below(sl["peak"], GRID_TRAIL_BPS):
                self._sell(orders, cid)
        grid_open = sum(
            1
            for cid, sl in self.slices.items()
            if sl["kind"] == "grid" and cid not in self.exiting
        )
        if grid_open < GRID_MAX_SLICES and close <= _bps_below(self.anchor, GRID_STEP_BPS):
            if n_buy == 0:
                before = cash_left
                cash_left = self._buy(
                    orders, cash_left, "grid", GRID_SLICE_USD * WHOLE_USD
                )
                if cash_left < before:
                    n_buy += 1

        # --- 3. trade-count guard: flip a slice until 22 trades filled ---
        if (
            self.scored >= GUARD_FROM_BAR
            and self.fills < GUARD_TARGET
            and (self.scored - GUARD_FROM_BAR) % GUARD_EVERY == 0
        ):
            guard_cid = None
            for cid, sl in self.slices.items():
                if sl["kind"] == "guard" and cid not in self.exiting:
                    guard_cid = cid
                    break
            if guard_cid is not None:
                self._sell(orders, guard_cid)
            elif n_buy == 0:
                before = cash_left
                cash_left = self._buy(
                    orders, cash_left, "guard", GUARD_SLICE_USD * WHOLE_USD
                )
                if cash_left < before:
                    n_buy += 1

        return orders


def on_batch(state, batch):
    bot = state.bot
    bot._apply_fills(batch)
    return bot.decide(state)


def on_hello(state):
    state.bot = ScalpBot(state)


makefun_bars.run(on_batch, on_hello=on_hello)
