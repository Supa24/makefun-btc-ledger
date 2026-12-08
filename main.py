# BTC Ledger bot (agent-fun/btc-ledger/v1), Python 3 stdlib only.
# Reads one BTC-quoted 15-minute candle per stdin line, answers exactly one
# decision line per input line on stdout, exits at EOF. Nothing on stderr.
# Deterministic: pure function of the candle stream (no clock, no randomness).
#
# Internal ledger mirrors the harness arithmetic exactly (integer floors):
#   value(q, p) = q * p // 10**12 ; afterFee(x) = x * 9970 // 10000
#   buy spend = E * pct // 100, filled at next candle's open:
#     qty = afterFee(spend) * 10**12 // open ; BTC falls by spend at the fill.
#   sell qty = E * pct // 100 * 10**12 // latest close, capped at the whole
#     position; proceeds = afterFee(value(qty, open)) at the next open.
# Fills are applied lazily: when an asset's next line arrives at exactly
# decided_t + STEP_MS, its pending order fills at that line's open; a later
# arrival means the order was rejected (no candle) and is discarded.

import json
import sys

STEP_MS = 15 * 60_000
QTY = 10 ** 12
START = 10 ** 12  # 1 BTC in pBTC
HOLD = {"action": "hold"}

ASSETS = ("ETH", "SOL", "RAY")


def after_fee(x):
    return x * 9970 // 10000


def value(q, p):
    return q * p // QTY


class Ledger:
    """Own view of balance, positions, latest closes and pending orders."""

    def __init__(self):
        self.btc = START
        self.qty = {a: 0 for a in ASSETS}
        self.latest = {}  # asset -> latest close (pBTC)
        self.pending = {}  # asset -> (side, amount, decided_t)
        # amount: spend (pBTC) for a buy, quantity (10^-12 units) for a sell.

    def equity(self):
        e = self.btc
        for a in ASSETS:
            q = self.qty[a]
            if q > 0 and a in self.latest:
                e += value(q, self.latest[a])
        # A waiting buy's BTC is still BTC, so it is already counted above.
        return e

    def available_btc(self):
        waiting = sum(
            amt for (side, amt, _t) in self.pending.values() if side == "buy"
        )
        return self.btc - waiting

    def resolve_pending(self, asset, t, open_):
        """Apply or drop this asset's pending order at its new candle."""
        p = self.pending.pop(asset, None)
        if p is None:
            return
        side, amount, decided_t = p
        if t != decided_t + STEP_MS:
            return  # no candle at the next step: rejected, nothing changed
        if side == "buy":
            q = after_fee(amount) * QTY // open_
            if q == 0:
                return  # zero_qty rejection: no BTC taken
            self.btc -= amount
            self.qty[asset] += q
        else:
            gross = value(amount, open_)
            self.btc += after_fee(gross)
            self.qty[asset] -= amount


# Per-asset market state, filled in by later strategy code.
state = {a: {"closes": []} for a in ASSETS}
ledger = Ledger()


def decide(line):
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset, t = c.get("asset"), c.get("t")
    open_s, close_s = c.get("open"), c.get("close")
    if asset not in ASSETS or type(t) is not int:
        return HOLD
    if not (
        isinstance(open_s, str) and open_s.isascii() and open_s.isdigit()
        and isinstance(close_s, str) and close_s.isascii() and close_s.isdigit()
    ):
        return HOLD
    if len(open_s) > 20 or len(close_s) > 20:
        return HOLD
    open_ = int(open_s)
    close = int(close_s)
    if open_ <= 0 or close <= 0:
        return HOLD
    ledger.resolve_pending(asset, t, open_)
    ledger.latest[asset] = close
    state[asset]["closes"].append(close)
    return strategy(asset, t, close)


# --- Strategy: selective trend-following with capital preservation -------
# Score = F * (1 - worst drawdown), so deep mark-to-market drawdowns are
# punished even if the trade later recovers. The momentum baseline buys 20%
# on every up candle and sells on every down candle: it churns fees in chop
# and rides reversals. This bot instead:
#   * enters only on a confirmed uptrend (fast EMA above slow EMA, positive
#     multi-candle momentum, price above the fast EMA),
#   * sizes modestly (BUY_PCT of E) under a total exposure cap,
#   * exits the whole position fast when the trend breaks or a trailing
#     stop from the post-entry peak is hit.
# All comparisons are on integer closes; EMAs are floats updated with a
# fixed recurrence, so decisions are a pure function of the stream.

EMA_FAST = 8
EMA_SLOW = 32
MOM_LOOKBACK = 32
MOM_MIN_NUM = 10   # entry needs momentum >= +1.0% over MOM_LOOKBACK (num/1000)
MOM_MIN_DEN = 1000
EXIT_MOM_NUM = -15  # exit when momentum <= -1.5%
BUY_PCT = 30
SELL_PCT = 100
EXPOSURE_CAP_NUM = 60  # total position value <= 60% of E
EXPOSURE_CAP_DEN = 100
TRAIL_NUM = 4  # trailing stop: 4% below the post-entry peak close
TRAIL_DEN = 100


def _ema(prev, x, n):
    if prev is None:
        return float(x)
    k = 2.0 / (n + 1)
    return prev + k * (x - prev)


def place_buy(asset, t, pct):
    e = ledger.equity()
    spend = e * pct // 100
    if spend <= 0 or spend > ledger.available_btc():
        return HOLD
    ledger.pending[asset] = ("buy", spend, t)
    st = state[asset]
    st["entry_ref"] = ledger.latest[asset]
    st["peak"] = ledger.latest[asset]
    return {"action": "buy", "pct": pct}


def place_sell(asset, t, pct):
    q = ledger.qty[asset]
    if q <= 0:
        return HOLD
    e = ledger.equity()
    want = e * pct // 100
    amount = want * QTY // ledger.latest[asset]
    if amount == 0:
        return HOLD
    if amount >= q:
        amount = q
    ledger.pending[asset] = ("sell", amount, t)
    return {"action": "sell", "pct": pct}


def strategy(asset, t, close):
    st = state[asset]
    closes = st["closes"]
    st["ema_f"] = _ema(st.get("ema_f"), close, EMA_FAST)
    st["ema_s"] = _ema(st.get("ema_s"), close, EMA_SLOW)
    holding = ledger.qty[asset] > 0 or (
        asset in ledger.pending and ledger.pending[asset][0] == "buy"
    )
    if ledger.qty[asset] > 0:
        if close > st.get("peak", close):
            st["peak"] = close
    if len(closes) <= MOM_LOOKBACK:
        return HOLD
    ref = closes[-1 - MOM_LOOKBACK]
    mom_num = (close - ref) * MOM_MIN_DEN  # momentum * 1000 vs ref
    if holding and ledger.qty[asset] > 0 and asset not in ledger.pending:
        trend_broke = st["ema_f"] < st["ema_s"]
        mom_broke = mom_num <= EXIT_MOM_NUM * ref
        peak = st.get("peak", close)
        trailed = close * TRAIL_DEN <= peak * (TRAIL_DEN - TRAIL_NUM)
        if trend_broke or mom_broke or trailed:
            return place_sell(asset, t, SELL_PCT)
        return HOLD
    if holding:
        return HOLD
    # Entry: confirmed uptrend only.
    if st["ema_f"] <= st["ema_s"]:
        return HOLD
    if close <= st["ema_f"]:
        return HOLD
    if mom_num < MOM_MIN_NUM * ref:
        return HOLD
    # Exposure cap across all assets.
    e = ledger.equity()
    exposed = e - ledger.btc
    if exposed * EXPOSURE_CAP_DEN >= e * EXPOSURE_CAP_NUM:
        return HOLD
    if asset in ledger.pending:
        return HOLD
    return place_buy(asset, t, BUY_PCT)


def main():
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
