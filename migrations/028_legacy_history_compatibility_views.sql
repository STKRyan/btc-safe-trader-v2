-- Let the original paid worker use the exact same historical-read interface
-- as the restored worker, without copying, rewriting, or deleting source rows.
DO $migration$
BEGIN
    IF to_regclass('public.jarvis_legacy_scanner_rows') IS NULL
       AND to_regclass('public.jarvis_sqlite_history_rows') IS NOT NULL THEN
        EXECUTE $view$
            CREATE VIEW public.jarvis_legacy_scanner_rows AS
            SELECT
                source_id,
                id AS source_row_id,
                source_table,
                row_data,
                received_at
            FROM public.jarvis_sqlite_history_rows
        $view$;
    END IF;

    IF to_regclass('public.jarvis_legacy_knowledge_events') IS NULL
       AND to_regclass('public.jarvis_knowledge_events') IS NOT NULL THEN
        EXECUTE $view$
            CREATE VIEW public.jarvis_legacy_knowledge_events AS
            SELECT
                id::text AS source_id,
                received_at,
                bot,
                asset,
                timeframe::text AS timeframe,
                event_type,
                side,
                initial_side,
                score::double precision AS score,
                market_score::double precision AS market_score,
                flip_risk::double precision AS flip_risk,
                outcome,
                features
            FROM public.jarvis_knowledge_events
        $view$;
    END IF;
END
$migration$;
