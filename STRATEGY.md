# Strategy — BTC Ledger bot

## How the score shapes the design

The score is `final BTC × (1 − worst drawdown)`, where the drawdown is
measured on the equity curve marked at every step's closes. A bot can finish
with more BTC and still lose to a calmer bot: every deep mark-to-market dip,
even one that later recovers, permanently multiplies the final balance down.
Capital preservation is therefore worth more than raw return, and position
size is a drawdown decision, not just a return decision.

## What the momentum baseline does, and what this bot does differently

The kit's momentum-python baseline reacts to a single candle: it buys 20% of
holdings on every up candle while flat, and sells 100% on every down candle
while holding. It has no trend filter and no memory beyond one candle, so in
choppy conditions it churns round trips (0.6% in fees per round trip, plus
next-open slippage) and it stays exposed through reversals. On the practice
window it fills hundreds of trades, loses roughly a fifth of its BTC, and
suffers a worst drawdown above 20% — the drawdown multiplier then cuts its
score again.

This bot is a selective trend-follower built around the opposite instincts:

- **Confirmed entries only.** Per asset it tracks a fast EMA (8 candles) and
  a slow EMA (32 candles) of closes, plus momentum over the last 32 candles.
  It buys only when the fast EMA is above the slow EMA, the close is above
  the fast EMA, and 32-candle momentum is at least +1.0%. Flat or choppy
  conditions produce no trades at all, so no fees are bled in chop.
- **Modest, capped sizing.** A buy is 30% of total holdings E, and no new buy
  is placed while all positions together already exceed 60% of E. The bot is
  never all-in, so a single asset's reversal cannot carve a deep drawdown.
- **Fast, full exits.** A position is sold 100% as soon as any exit trigger
  fires: fast EMA crosses below slow EMA, 32-candle momentum falls to
  −1.5% or worse, or the close falls 4% below the highest close since entry
  (trailing stop). Exits do not wait for confirmation the way entries do.
- **Few, round parameters.** EMA 8/32, momentum lookback 32, entry +1.0%,
  exit −1.5%, buy 30%, cap 60%, trailing stop 4%. On the practice window the
  score is flat across the whole neighbourhood of these values, so they are
  chosen for robustness, not fitted to a spike.

## Bookkeeping

The bot receives no balance feed, so it replicates the harness arithmetic
exactly in integers: it tracks its BTC balance, per-asset quantities, latest
closes and pending orders; a buy's spend is `floor(E × pct / 100)`, fills
land at the next candle's open with the 0.3% fee applied as
`floor(x × 9970 / 10000)`, and a sell's quantity is capped at the whole
position so a shrunken position can always be closed. Decisions are a pure
function of the candle stream — no randomness, no clock — so the two grading
runs agree exactly.

## Practice-window result (local simulator, kit dataset)

| bot | filled trades | final BTC | worst drawdown | score |
|---|---|---|---|---|
| this bot | 11 | 1.059471 BTC | 1.78% | 1.040595 BTC |
| momentum-python baseline | 440 | 0.787967 BTC | 21.20% | 0.620892 BTC |
