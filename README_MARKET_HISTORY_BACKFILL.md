# One-time historical market backfill

The existing worker can run the public Kalshi and Polymarket history importer without creating another Render service.

## Enable

Set this environment variable on the existing worker service:

- `JARVIS_HISTORY_BACKFILL=enabled`

Optional safeguards:

- `JARVIS_HISTORY_EXPECTED_DATABASE=master_trader_prod_db_fwof` (default)
- `JARVIS_HISTORY_MAX_DB_SIZE_GB=4.0` (default; stops before the 5 GB production allocation is filled)

The worker starts the import in a daemon thread after its normal database initialization. A PostgreSQL advisory lock ensures only one worker instance runs it. A control row prevents repeat runs after completion. If the worker restarts mid-import, the importer can safely rerun because inserts are idempotent.

## What it imports

- Polymarket: each outcome token's full market-life history at permanent 3-hour resolution, plus recent 5-minute history.
- Kalshi: archived market candles from 2020-01-01, where the public API provides them. The market catalog is paginated once per run and bucketed by asset; candle requests are clipped to each market's open/close lifetime to avoid repeatedly requesting years of empty time ranges.
- Assets: BTC, ETH, SOL, XRP, ZEC, HYPE, DOGE, BNB, Gold, Silver, Oil.

The importer checks `current_database()` against the expected target before creating any history tables. It only creates the dedicated history, ingest-run, and one-time control tables. It does not modify user accounts, subscriptions, paper-call counts, trading ledgers, or place orders.

Check Render worker logs for `JARVIS_HISTORY_BACKFILL started/completed/failed`. The `market_ingest_runs` table records provider/asset results. The dashboard will remain empty until rows are imported.

Historical order-book depth and fills are not available from these price-history endpoints. The live worker continues collecting its normal live evidence.
