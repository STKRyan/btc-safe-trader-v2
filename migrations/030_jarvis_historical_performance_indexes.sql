-- Targeted indexes for the archived Jarvis performance dashboard.
-- Some legacy deployments expose jarvis_legacy_scanner_rows as a compatibility
-- VIEW. Index only when the relation is a physical table; never fail startup
-- on the older view-backed database.

DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM pg_class c
    JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public'
      AND c.relname='jarvis_legacy_scanner_rows'
      AND c.relkind IN ('r','p')
  ) THEN
    CREATE INDEX IF NOT EXISTS jarvis_legacy_brain_vote_baseline_idx
    ON public.jarvis_legacy_scanner_rows
      ((row_data->>'asset'), (row_data->>'timeframe'), (upper(row_data->>'result')))
    WHERE source_table='brain_vote_journal'
      AND row_data->>'brain'='INITIAL_MAJORITY'
      AND upper(row_data->>'status')='RESOLVED'
      AND upper(row_data->>'result') IN ('WIN','LOSS');

    CREATE INDEX IF NOT EXISTS jarvis_legacy_brain_vote_summary_idx
    ON public.jarvis_legacy_scanner_rows
      ((row_data->>'brain'), (upper(row_data->>'result')), (upper(row_data->>'status')))
    WHERE source_table='brain_vote_journal';

    CREATE INDEX IF NOT EXISTS jarvis_legacy_forecast_resolved_idx
    ON public.jarvis_legacy_scanner_rows
      ((row_data->>'asset'), (row_data->>'timeframe'), (upper(row_data->>'outcome')))
    WHERE source_table='forecast_journal'
      AND upper(row_data->>'status')='RESOLVED';
  END IF;
END
$$;
