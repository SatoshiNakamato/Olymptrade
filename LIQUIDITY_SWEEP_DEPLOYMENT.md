# EUR/USD liquidity-sweep deployment checklist

## Current release status

- Strategy core and deterministic state helpers are under review in PR #32.
- The existing production scanner is not switched to this strategy.
- No broker execution code is present.
- Live activation remains disabled until the data adapter and human alert interface are verified.

## Data source decision (Tier 0A)

- **Biquote is the sole source for EUR/USD live bid/ask quotes, M5 and D1.** Its M5 history depth is 288 bars and D1 depth is 500 bars. Until a broker spread is available, Biquote spread is explicitly a proxy and must be below 0.8 pips; quote output labels proxy mode and leaves broker spread unset. Quote freshness is instrumented through inter-update timestamps over a seven-day observation window; the reject threshold is `max(5 seconds, measured p95 × 1.5)`. Every stale-quote rejection logs measured age and threshold. Until the cadence recorder has sufficient seven-day observations, the five-second floor applies.
- **Massive is the exclusive H1 provider** (`C:EURUSD)); it supplies the entire H1 series (minimum 250 completed, hour-aligned bars). No Biquote H1 stitching, no cross-provider splicing, and no substitution to D1 or a 168-bar EMA are permitted. EMA200 arming requires at least 200 completed H1 bars; provider acceptance requires 250.
- **Biquote M5 overlap is validation only, never consumed by the EMA.** At least 20 hour-aligned buckets are required. Close, high and low mean absolute differences are each limited to 1.5 pips, and no individual bucket/field may exceed 3.0 pips. Any breach suspends arming until explicit human clearance.
- Cross-feed validation runs at integration and once per UTC day. The latest daily MAD is persisted. Provider outage, insufficient overlap/history, malformed bars, or failed validation blocks arming. Configure `MASSIVE_API_KEY` as a deployment secret; never commit credentials.
- Massive's documented FX aggregates are quote-derived and support custom UTC time ranges; forex history entitlement depends on plan. Verify the account's access before deployment. See [Massive forex aggregate documentation](https://massive.com/docs/rest/forex/aggregates/custom-bars) and [Massive forex history by plan](https://massive.com/knowledge-base/article/how-much-historical-stock-data-does-massive-have).

## Required before live activation

- [x] Typed Biquote adapter contract for EUR/USD live bid/ask, completed M5 and D1; Massive-only H1 adapter with 250-bar minimum.
- [ ] Verify deployment Massive plan/API key returns at least 250 completed H1 bars and integration cross-feed check passes.
- [ ] Separate 24-hour feed supplies the complete London 00:00–06:59 Asian range.
- [x] Biquote live bid/ask contract; missing/stale quotes fail closed and freshness telemetry records inter-update cadence.
- [ ] Wire the verified-data loader into the isolated strategy runner before any ARM/FIRE path; do not alter the production scanner.
- [ ] Feed timestamps, candle close times, D1 rollover and price precision are verified against the intended broker.
- [ ] Resolve the written-rule conflicts listed in the PR discussion: same-day versus same-block level reuse; slippage AND spread versus the hard spread gate; ACK-time quote versus actual manual fill.
- [ ] Choose alert platform and implement authenticated ACK/MISS interaction, repeat sound, amber escalation and 90-second/next-bar hard cut.
- [ ] Persist state atomically; prove daily lock and loss stand-down survive restart.
- [ ] Verify full 3-line FIRE checklist and manual result capture.
- [ ] Confirm daily cross-feed revalidation is invoked by the strategy runner; any divergence suspends arming until human clearance.
- [ ] Run silent mode through complete London and NY blocks with no outbound trade alerts.
- [ ] Complete 12-month bid/ask tick replay and chronological walk-forward OOS report with the selected payout schedule.
- [ ] Review all tests and CI checks; only then approve live-primary activation.

## Operational safety

- The bot only generates information and never submits broker orders.
- A MISS or STAND DOWN never sets the daily lock.
- Only confirmed manual placement (ACK contract) sets the daily lock.
- Never infer a trade result from a price alert; the user must enter WIN, LOSS or TIE.
- Do not publish hit rate, expectancy or profit factor until real historical replay has completed.
