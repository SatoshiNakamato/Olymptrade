# EUR/USD liquidity-sweep deployment checklist

## Current release status

- Strategy core and deterministic state helpers are under review in PR #32.
- The existing production scanner is not switched to this strategy.
- No broker execution code is present.
- Live activation remains disabled until the data adapter and human alert interface are verified.

## Required before live activation

- [ ] EUR/USD-only data adapter supplies completed M5, H1 and D1 bars.
- [ ] Separate 24-hour feed supplies the complete London 00:00–06:59 Asian range.
- [ ] Live bid and ask quotes are available at ARM and FIRE; missing/stale quotes fail closed.
- [ ] Feed timestamps, candle close times, D1 rollover and price precision are verified against the intended broker.
- [ ] Resolve the written-rule conflicts listed in the PR discussion: same-day versus same-block level reuse; slippage AND spread versus the hard spread gate; ACK-time quote versus actual manual fill.
- [ ] Choose alert platform and implement authenticated ACK/MISS interaction, repeat sound, amber escalation and 90-second/next-bar hard cut.
- [ ] Persist state atomically; prove daily lock and loss stand-down survive restart.
- [ ] Verify full 3-line FIRE checklist and manual result capture.
- [ ] Run silent mode through complete London and NY blocks with no outbound trade alerts.
- [ ] Complete 12-month bid/ask tick replay and chronological walk-forward OOS report with the selected payout schedule.
- [ ] Review all tests and CI checks; only then approve live-primary activation.

## Operational safety

- The bot only generates information and never submits broker orders.
- A MISS or STAND DOWN never sets the daily lock.
- Only confirmed manual placement (ACK contract) sets the daily lock.
- Never infer a trade result from a price alert; the user must enter WIN, LOSS or TIE.
- Do not publish hit rate, expectancy or profit factor until real historical replay has completed.
