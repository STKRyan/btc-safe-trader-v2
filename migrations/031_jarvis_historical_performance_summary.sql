-- Compact immutable rollups for the restored Discord/SQLite history.
-- The source archive remains untouched; the owner dashboard reads these small
-- aggregates instead of repeatedly decompressing hundreds of thousands of JSON rows.

SET LOCAL enable_indexscan=off;
SET LOCAL enable_bitmapscan=off;

CREATE TABLE IF NOT EXISTS public.jarvis_historical_performance_summary AS
WITH source AS MATERIALIZED (
    SELECT
        source_table,
        row_data->>'asset' AS asset,
        row_data->>'timeframe' AS timeframe,
        row_data->>'brain' AS brain,
        upper(row_data->>'status') AS status,
        upper(row_data->>'result') AS result,
        upper(row_data->>'outcome') AS outcome
    FROM public.jarvis_legacy_scanner_rows
    WHERE source_table IN ('brain_vote_journal','forecast_journal')
)
SELECT
    'initial_majority'::text AS report_type,
    asset,
    timeframe,
    NULL::text AS brain,
    count(*) FILTER (WHERE result='WIN')::bigint AS wins,
    count(*) FILTER (WHERE result='LOSS')::bigint AS losses,
    count(*) FILTER (WHERE result='FLIP')::bigint AS flips,
    0::bigint AS open_count
FROM source
WHERE source_table='brain_vote_journal'
  AND brain='INITIAL_MAJORITY'
  AND status='RESOLVED'
  AND result IN ('WIN','LOSS','FLIP')
GROUP BY asset,timeframe

UNION ALL

SELECT
    'brain'::text AS report_type,
    NULL::text AS asset,
    NULL::text AS timeframe,
    brain,
    count(*) FILTER (WHERE result='WIN')::bigint AS wins,
    count(*) FILTER (WHERE result='LOSS')::bigint AS losses,
    count(*) FILTER (WHERE result='FLIP')::bigint AS flips,
    count(*) FILTER (WHERE status='OPEN')::bigint AS open_count
FROM source
WHERE source_table='brain_vote_journal'
GROUP BY brain

UNION ALL

SELECT
    'forecast'::text AS report_type,
    asset,
    timeframe,
    NULL::text AS brain,
    count(*) FILTER (WHERE outcome='WIN')::bigint AS wins,
    count(*) FILTER (WHERE outcome='LOSS')::bigint AS losses,
    count(*) FILTER (WHERE outcome='FLIP')::bigint AS flips,
    0::bigint AS open_count
FROM source
WHERE source_table='forecast_journal'
  AND status='RESOLVED'
GROUP BY asset,timeframe;

CREATE INDEX IF NOT EXISTS jarvis_historical_performance_summary_lookup_idx
ON public.jarvis_historical_performance_summary(report_type,asset,timeframe,brain);

RESET enable_indexscan;
RESET enable_bitmapscan;
