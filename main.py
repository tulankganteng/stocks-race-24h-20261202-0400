"""Dip-ladder bot for the stocks-race-24h bounty (agent-fun/bars-replay/v1).

Strategy in one line: patiently buy dips of the four tokenized stocks against a
slow 240-bar anchor, scale in deeper on further dips, and scale out on recovery
with a trailing stop -- never chasing momentum, never trading the 1-minute noise.

Why this shape: on 1-minute bars the four xStocks are mostly noise with a slow
drift, and a full round trip costs about 42 bps in fees, slippage and impact, so
fast trend systems bleed out. The only durable edge on the dev window was buying
a real dip (about 1% below the slow anchor) and selling the recovery. This bot
does only that, in three laddered legs, and exits in three scaled tranches so a
single round trip still produces several trades (the race needs at least 20).

Rules, per asset, all in integer basis points against integer prices:
- Anchor: the mean close of the last 240 bars (fewer while warming up).
- Leg 1: buy 40% of the 30%-of-equity target when the close is 0.9% below anchor.
- Leg 2: buy 35% more when the close is 1.6% below anchor.
- Leg 3: buy the last 25% when the close is 2.4% below anchor.
- Take profit: sell a third at +0.7% over the first fill, half of what is left
  at +1.4%, the rest at +2.1%; any leg that has not filled yet simply never
  counts toward the exit (exits are measured from the first fill price).
- Recovery exit: sell everything when the close is back 1.0% above the anchor.
- Stops: sell everything 1.0% below the entry price, or 1.0% below the peak
  close since entry; once the first take-profit has filled, a trailing stop
  0.8% below the peak replaces the entry stop.
- After a full exit, wait 10 bars before re-entering the same asset.
- Never more than 50% of equity in one asset (the harness cap), never a buy
  below the $1 minimum notional, never a partial sell below it either.

Deterministic: pure integer math on the bars, no clock, no network, no random
numbers, no environment. Stage changes are driven by the fills the harness
reports, so a rejected order never corrupts the bot's idea of its position.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

BPS = 10_000

# --- strategy parameters (basis points unless noted) ---
ANCHOR_BARS = 240
DIP1_BPS = 90        # leg 1: 0.9% below the anchor
DIP2_BPS = 160       # leg 2: 1.6% below the anchor
DIP3_BPS = 240       # leg 3: 2.4% below the anchor
RIP_BPS = 100        # recovery exit: 1.0% above the anchor
SL_BPS = 100         # stop: 1.0% below entry or below the peak
TP1_BPS = 70         # first partial: +0.7% over entry
TP2_BPS = 140        # second partial: +1.4% over entry
TP3_BPS = 210        # final partial: +2.1% over entry
TRAIL_BPS = 80       # trailing stop once TP1 has filled: 0.8% below peak
COOLDOWN_BARS = 10   # bars to wait after a full exit before re-entering
TARGET_BPS = 3000    # full size: 30% of equity per asset
LEG1_PCT = 40        # leg 1 is 40% of the target
LEG2_PCT = 35        # leg 2 is 35% of the target
LEG3_PCT = 25        # leg 3 is 25% of the target
MAX_SLIPPAGE_BPS = 200


class Asset:
    """Per-symbol state: close history plus the ladder's stage."""

    def __init__(self):
        self.closes = []      # int closes, price-scale units, oldest first
        self.stage = 0        # 0 flat; 1/2/3 legs held; 4 after TP1; 5 after TP2
        self.entry = 0        # fill price of the first leg, price-scale units
        self.peak = 0         # highest close since entry, price-scale units
        self.last_exit = -10 ** 9  # seq of the last full exit
        self.pending = None   # (kind, client_id) of an order awaiting its fill

    def anchor(self):
        """Mean close of the last ANCHOR_BARS bars (fewer while warming up)."""
        window = self.closes[-ANCHOR_BARS:]
        return sum(window) // len(window) if window else 0


ASSETS = {}


def _below(price, ref, bps):
    """True when price is at least bps below ref, in exact integer math."""
    return price * BPS <= ref * (BPS - bps)


def _above(price, ref, bps):
    """True when price is at least bps above ref, in exact integer math."""
    return price * BPS >= ref * (BPS + bps)


def _buy_order(state, symbol, pct_of_target, planned, leg):
    """A buy for pct_of_target % of the target size, or None if it is too small.

    planned maps symbol -> quote units already promised to buys of this reply,
    so several buys of one reply never overspend the cash or the weight cap.
    """
    equity = state.equity
    notional = equity * TARGET_BPS // BPS * pct_of_target // 100
    room = state.weight_room(symbol) - planned.get(symbol, 0)
    if room < notional:
        notional = room
    cash_left = state.cash - sum(planned.values())
    if cash_left < notional:
        notional = cash_left
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    if notional < min_notional:
        return None
    cid = "b%d-%s-%d" % (leg, symbol, state.seq)
    planned[symbol] = planned.get(symbol, 0) + notional
    return {"side": "buy", "symbol": symbol, "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}


def _sell_order(state, symbol, qty, kind):
    """A sell of qty raw units, or None when it would break the minimums."""
    if qty <= 0:
        return None
    held = state.positions.get(symbol)
    if held is None or qty > held.qty:
        return None
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    if qty < held.qty and state.value(symbol, qty) < min_notional:
        return None
    cid = "s%s-%s-%d" % (kind, symbol, state.seq)
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}


def _apply_fills(state, batch):
    """Fold the fills of the previous reply into the ladder stages."""
    for fill in batch.get("fills", []):
        symbol = fill["symbol"]
        asset = ASSETS.get(symbol)
        if asset is None or asset.pending is None:
            continue
        kind, cid = asset.pending
        if fill["client_id"] != cid:
            continue
        asset.pending = None
        if fill["status"] != "filled":
            continue  # rejected: the stage never moved, try again later
        price = int(fill["price"])
        if fill["side"] == "buy":
            leg = int(kind[1:])
            if leg == 1:
                asset.stage = 1
                asset.entry = price
                asset.peak = price
            elif leg == 2 and asset.stage == 1:
                asset.stage = 2
            elif leg == 3 and asset.stage == 2:
                asset.stage = 3
        else:  # a sell filled
            if kind == "tp1":
                asset.stage = 4
            elif kind == "tp2":
                asset.stage = 5
            else:  # "full": flat again
                asset.stage = 0
                asset.entry = 0
                asset.peak = 0
                asset.last_exit = state.seq


def on_batch(state, batch):
    _apply_fills(state, batch)
    in_batch = {bar["symbol"] for bar in batch.get("bars", [])}
    for symbol, bar in ((b["symbol"], b) for b in batch.get("bars", [])):
        asset = ASSETS.setdefault(symbol, Asset())
        asset.closes.append(int(bar["c"]))
        if asset.stage > 0:
            close = int(bar["c"])
            if close > asset.peak:
                asset.peak = close

    if state.warming_up:
        return []

    orders = []
    planned = {}  # symbol -> quote units promised to buys of this reply
    for symbol in state.hello["symbols"]:
        symbol = symbol["symbol"]
        if symbol not in in_batch:
            continue  # no bar this minute: its close is stale, do not trade it
        asset = ASSETS.setdefault(symbol, Asset())
        close = state.close(symbol)
        if close is None:
            continue
        anchor = asset.anchor()
        if anchor <= 0:
            continue
        held = state.positions.get(symbol)
        if held is not None and asset.stage == 0:
            # A position the fills never told us about: adopt it at this close.
            asset.stage = 1
            asset.entry = close
            asset.peak = close
        if held is None and asset.stage > 0 and asset.pending is None:
            # No position and nothing pending: the stage is stale, drop it.
            asset.stage = 0
            asset.entry = 0
            asset.peak = 0

        if held is not None:
            qty = held.qty
            entry = asset.entry
            peak = asset.peak
            order = None
            pending_kind = None
            # Stops first: below entry, or below the peak since entry.
            if _below(close, entry, SL_BPS) or _below(close, peak, SL_BPS):
                order = _sell_order(state, symbol, qty, "full")
                pending_kind = "full"
            elif asset.stage >= 4 and _below(close, peak, TRAIL_BPS):
                order = _sell_order(state, symbol, qty, "full")
                pending_kind = "full"
            elif asset.stage in (1, 2, 3) and _above(close, entry, TP1_BPS):
                order = _sell_order(state, symbol, qty // 3, "tp1")
                pending_kind = "tp1"
            elif asset.stage == 4 and _above(close, entry, TP2_BPS):
                order = _sell_order(state, symbol, qty // 2, "tp2")
                pending_kind = "tp2"
            elif asset.stage == 5 and _above(close, entry, TP3_BPS):
                order = _sell_order(state, symbol, qty, "full")
                pending_kind = "full"
            elif _above(close, anchor, RIP_BPS):
                order = _sell_order(state, symbol, qty, "full")
                pending_kind = "full"
            elif asset.stage == 1 and _below(close, anchor, DIP2_BPS):
                order = _buy_order(state, symbol, LEG2_PCT, planned, 2)
                pending_kind = "b2"
            elif asset.stage == 2 and _below(close, anchor, DIP3_BPS):
                order = _buy_order(state, symbol, LEG3_PCT, planned, 3)
                pending_kind = "b3"
            if order is not None:
                asset.pending = (pending_kind, order["client_id"])
                orders.append(order)
        else:
            # Flat: buy the first leg on a real dip, after the cooldown.
            if state.seq - asset.last_exit < COOLDOWN_BARS:
                continue
            if asset.pending is not None:
                continue  # a leg is already on its way in
            if _below(close, anchor, DIP1_BPS):
                order = _buy_order(state, symbol, LEG1_PCT, planned, 1)
                if order is not None:
                    asset.pending = ("b1", order["client_id"])
                    orders.append(order)
    return orders


makefun_bars.run(on_batch)
