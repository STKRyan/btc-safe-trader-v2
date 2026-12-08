-- Speed up repeated historical reads used by Jarvis' three-brain decisions.
-- The restored database has a real archive table; the original paid database
-- exposes the same shape through a compatibility view over jarvis_sqlite_history_rows.
DO $migration$
DECLARE
    legacy_kind "char";
    legacy_knowledge_kind "char";
BEGIN
    SELECT c.relkind
      INTO legacy_kind
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public'
       AND c.relname = 'jarvis_legacy_scanner_rows';

    IF legacy_kind = 'r' THEN
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_legacy_brain_vote_snipe_idx
            ON public.jarvis_legacy_scanner_rows
            (source_table, (upper(row_data->>'asset')), (row_data->>'timeframe'),
             (row_data->>'id'), source_row_id DESC)
        $idx$;
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_legacy_forecast_lookup_idx
            ON public.jarvis_legacy_scanner_rows
            (source_table, (row_data->>'market_id'), (row_data->>'timeframe'),
             source_row_id DESC)
        $idx$;
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_legacy_observations_lookup_idx
            ON public.jarvis_legacy_scanner_rows
            (source_table, (upper(row_data->>'asset')), (row_data->>'timeframe'),
             (row_data->>'id'), source_row_id DESC, (row_data->>'market_id'))
        $idx$;
    ELSIF to_regclass('public.jarvis_sqlite_history_rows') IS NOT NULL THEN
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_sqlite_brain_vote_snipe_idx
            ON public.jarvis_sqlite_history_rows
            (source_table, (upper(row_data->>'asset')), (row_data->>'timeframe'),
             (row_data->>'id'), id DESC)
        $idx$;
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_sqlite_forecast_lookup_idx
            ON public.jarvis_sqlite_history_rows
            (source_table, (row_data->>'market_id'), (row_data->>'timeframe'), id DESC)
        $idx$;
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_sqlite_observations_lookup_idx
            ON public.jarvis_sqlite_history_rows
            (source_table, (upper(row_data->>'asset')), (row_data->>'timeframe'),
             (row_data->>'id'), id DESC, (row_data->>'market_id'))
        $idx$;
    END IF;

    SELECT c.relkind
      INTO legacy_knowledge_kind
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname = 'public'
       AND c.relname = 'jarvis_legacy_knowledge_events';

    IF legacy_knowledge_kind = 'r' THEN
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_legacy_knowledge_lookup_idx
            ON public.jarvis_legacy_knowledge_events
            (upper(asset), timeframe, event_type, received_at DESC)
        $idx$;
    ELSIF to_regclass('public.jarvis_knowledge_events') IS NOT NULL THEN
        EXECUTE $idx$
            CREATE INDEX IF NOT EXISTS jarvis_knowledge_lookup_idx
            ON public.jarvis_knowledge_events
            (upper(asset), (timeframe::text), event_type, received_at DESC)
        $idx$;
    END IF;
END
$migration$;
