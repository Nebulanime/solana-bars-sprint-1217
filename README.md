# Cash-Default Washout Dip + Confirmed Trend Sleeve IV

[![Bounty](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![Rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/Nebulanime/solana-bars-sprint-1217/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)
[![Reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/Nebulanime/solana-bars-sprint-1217/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e)

A cash-default hourly-bars strategy for the make.fun Solana sprint. Most of the
time the book sits in cash and waits; capital only moves when a symbol washes
out hard relative to its own volatility, or when a confirmed broad trend
sleeve is in place.

## Strategy

- **Washout dip sleeve (primary).** Buy when the 8-bar return falls below
  `-3x` the symbol's volatility unit (`VOL_BPS`). Score scales with how violent
  the washout was, so the deepest relative drops are filled first.
- **Confirmed trend sleeve (secondary).** Only when the 24-bar basket median is
  above `+300` bps with at least 5 names positive: buy symbols whose 24-bar
  momentum exceeds `3x` vol and whose close is above their 24-bar average.
- **Urgency fallback.** If fewer than 8 trades have been filled late in the
  session, the strategy tops up the three strongest 13-bar movers with a small
  trend-size ticket so the book does not stay idle.
- **Cash default.** Symbol weight is capped at `24.5%` of equity, total exposure
  at `95%`, and cash usage at `98%` (tighter under drawdown). Half of that
  budget is reserved for entries and slippage is priced into every order.

## Risk Rules

- **Volatility-aware stops.** Hard stop is the tighter of `-550` bps or
  `-5x` the symbol's vol unit, so high-vol names are cut sooner.
- **Take profits and time stops.** Dip sleeve targets `+350` bps with a 24-bar
  max hold; trend sleeve targets `+700` bps with a 60-bar max hold. Trend
  positions also exit when the basket median rolls below `-200` bps.
- **Trailing exit.** Once a position is up more than `+150` bps, a `350` bps
  give-back from its peak exits it.
- **Drawdown brakes.** Past `700` bps off the equity peak, target sizes and
  per-bar buy count are halved and the cash cap tightens to `80%`; past
  `1100` bps no new risk is taken at all.
- **No duplicate or churn orders.** A symbol with a pending sell is never
  re-sold or immediately re-bought, and entries are paced to at most 4 buys
  per bar (2 under drawdown) on top of the exchange order caps.
- **Cooldowns.** After any exit, a symbol is benched for 3 bars to avoid
  re-entering the same failed dip.

## Layout

- `main.py` — strategy logic plus the `on_hello` / `on_batch` protocol hooks.
- `vendor/makefun_bars.py` — bars-replay harness shipped with the sprint.
- `.makefun/owner.json` — sprint payout wallet for this entry.

## Usage

```bash
python main.py
```

The bot speaks the standard bars-replay protocol: `on_hello` receives the
session config (capital scale, symbols, order caps), `on_batch` receives each
hourly bar batch plus fills, and orders are returned as plain dicts with
`client_id`, `side`, `symbol`, and either `notional_quote_units` (buys) or
`qty` (sells). Standard library only; the `vendor/makefun_bars.py` harness is
loaded from the repo root. No network, keys, or state beyond the process.

Tunables live as constants at the top of `main.py` (targets, stops, exposure,
drawdown tiers, buy pacing, cooldowns). The strategy is long-only and keeps
the book in cash whenever no washout or confirmed-trend setup qualifies.
