# EUR/USD liquidity-sweep deployment checklist

## Current release status

- Strategy core and deterministic state helpers are under review in PR #32.
- The existing production scanner is not switched to this strategy.
- No broker execution code is present.
- Live activation remains disabled until the data adapter and human alert interface are verified.

## Data source decision (Tier 0A)

- **Biquote is the sole source for EUR/USD live bid/ask quotes, M5 and D1.** Its M5 history depth is 288 bars and D1 depth is 500 bars. Until a broker spread is available, Biquote spread is explicitly a proxy and must be below 0.8 pips; quote output labels proxy mode and leaves broker spread unset. Quote freshness is instrumented through inter-update timestamps over a seven-day observation window; the reject threshold is `max(5 seconds, measured p95 × 1.5)`. Every stale-quote rejection logs measured age and threshold. Until the cadence recorder has sufficient seven-day observations, the five-second floor applies.
- **Massive is the exclusive H1 provider** (`C:EURUSD`); its published forex-bar methodology states that bars are built from bid quotes (not trades or mid). The public documentation does not identify the underlying liquidity provider/LP, so that identity remains unverified and must not be guessed. Massive supplies the entire H1 series (minimum 250 completed, UTC epoch-millisecond timestamps aligned exactly to HH:00:00). No Biquote H1 stitching, no cross-provider splicing, and no substitution to D1 or a 168-bar EMA are permitted. EMA200 arming requires at least 200 completed H1 bars; provider acceptance requires 250.
- **Permanent cross-feed basis risk:** sweep levels are sourced from Biquote D1, while directional bias is sourced from Massive H1. Massive H1 is bid-derived; Biquote's exact OHLC quote basis and Massive's underlying LP are not publicly established here. The feeds can therefore differ structurally. Keep this documented as known basis risk; the 25-pip level-proximity gate does not eliminate quote-basis differences.
- **Biquote M5 overlap is validation only, never consumed by the EMA.** At least 20 hour-aligned buckets are required. Close, high and low mean absolute differences are each limited to 1.5 pips, and no individual bucket/field may exceed 3.0 pips. Any breach suspends arming until explicit human clearance.
- Cross-feed validation runs at integration and once per UTC day. The latest daily MAD is persisted. Provider outage, insufficient overlap/history, malformed bars, or failed validation blocks arming. Configure `MASSIVE_API_KEY` as a deployment secret; never commit credentials.
- To create the auditable real-data result after setting `MASSIVE_API_KEY` and `MASSIVE_PLAN_TIER`, run `python -m binary_signal_bot.validate_live_feeds --output artifacts/massive_biquote_integration.json`. The command records the real provider bar count, overlap count, signed means and MADs; it fails nonzero on a failed validation. Commit the resulting JSON only after a genuine successful run—never replace missing measurements with synthetic values.
- **Plan/runtime dependency:** the documented Currencies Starter tier is the minimum suitable tier for live real-time forex data and 10+ years of history; the Basic tier is limited to 5 API calls/minute, 2 years of history and end-of-day data. Starter advertises unlimited API calls. The startup probe logs `MASSIVE_PLAN_TIER` and must obtain at least 250 completed H1 bars; set that environment variable truthfully (for example `CURRENCIES_STARTER`). A 12-month H1 backtest fits within Starter history. Massive's terms permit personal-use storage while licensed; if the subscription/license ends, stored data and caches must be deleted within 30 days. Do not use cached vendor data for redistribution or commercial use without confirming the applicable license. Sources: [forex aggregate construction](https://massive.com/docs/rest/forex/overview), [Currencies pricing and request limits](https://massive.com/pricing?product=currencies), [history by plan](https://massive.com/knowledge-base/article/how-much-historical-stock-data-does-massive-have), [market data terms](https://massive.com/legal/market-data-terms-of-service).

## Required before live activation

- [x] Typed Biquote adapter contract for EUR/USD live bid/ask, completed M5 and D1; Massive-only H1 adapter with 250-bar minimum.
- [ ] Verify deployment Massive plan/API key returns at least 250 completed H1 bars and integration cross-feed check passes; commit the real measured close/high/low signed mean, MAD and overlap bar count as a JSON artifact.
- [ ] Complete the seven-day Biquote cadence observation and record measured p95 quote freshness in the PR; the configured threshold remains `max(5s, p95 × 1.5)`.
- [ ] Confirm the precise Biquote candle price basis and obtain vendor confirmation of Massive's underlying LP if available; LP is not disclosed in the public docs.
- [ ] Separate 24-hour feed supplies the complete London 00:00–06:59 Asian range.
- [x] Biquote live bid/ask contract; missing/stale quotes fail closed and freshness telemetry records inter-update cadence.
- [ ] Wire the verified-data loader into the isolated strategy runner before any ARM/FIRE path; do not alter the production scanner.
- [ ] Feed timestamps, candle close times, D1 rollover and price precision are verified against the intended broker.
- [ ] Resolve the written-rule conflicts listed in the PR discussion: same-day versus same-block level reuse; slippage AND spread versus the hard spread gate; ACK-time quote versus actual manual fill.
- [x] Telegram ACK/MISS transport module added with idempotent callback IDs, single-use state, 120-second callback expiry, original-message edit, 15-second repeat notifications, 60-second amber escalation and 90-second/next-M5-close hard cut. It is transport logic only: the isolated runner must invoke `send_fire()`, call `tick()` on its alert loop, and route Telegram webhook updates to `handle_update()`; this wiring is not yet complete. Configure `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` and a high-entropy `TELEGRAM_WEBHOOK_SECRET` as deployment secrets; webhook updates are rejected unless the matching secret header is supplied. Synthetic tests run in CI.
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
