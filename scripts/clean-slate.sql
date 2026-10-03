BEGIN;
SET LOCAL lock_timeout = '5s';
DO $$
DECLARE preserved_settings jsonb; preserved_config jsonb; preserved_oauth jsonb; preserved_sources jsonb;
BEGIN
 IF NOT pg_try_advisory_xact_lock(738508925::bigint) THEN
  RAISE EXCEPTION 'Workflow lock is held; refusing reset';
 END IF;
 LOCK TABLE public.sources, public.workflow_runs IN ACCESS EXCLUSIVE MODE;
 SELECT jsonb_agg(to_jsonb(t) ORDER BY key) INTO preserved_settings FROM public.settings t;
 SELECT jsonb_agg(to_jsonb(t) ORDER BY revision) INTO preserved_config FROM public.configuration_snapshots t;
 SELECT jsonb_agg(to_jsonb(t) ORDER BY id) INTO preserved_oauth FROM public.youtube_oauth_credentials t;
 SELECT jsonb_agg(to_jsonb(t) - 'status' - 'updated_at' ORDER BY id) INTO preserved_sources FROM public.sources t;
 TRUNCATE public.analytics_snapshots, public.youtube_uploads, public.workflow_events,
  public.artifacts, public.clip_candidates, public.transcripts, public.workflow_runs,
  public.workflow_operation_claims, langgraph.checkpoint_writes,
  langgraph.checkpoint_blobs, langgraph.checkpoints;
 UPDATE public.sources SET status = 'registered', updated_at = now();
 IF preserved_settings IS DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY key) FROM public.settings t)
  OR preserved_config IS DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY revision) FROM public.configuration_snapshots t)
  OR preserved_oauth IS DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM public.youtube_oauth_credentials t)
  OR preserved_sources IS DISTINCT FROM (SELECT jsonb_agg(to_jsonb(t) - 'status' - 'updated_at' ORDER BY id) FROM public.sources t)
 THEN RAISE EXCEPTION 'Preserved data changed; rolling back reset'; END IF;
END $$;
COMMIT;
SELECT 'runs' AS kind,count(*) FROM public.workflow_runs
UNION ALL SELECT 'clips',count(*) FROM public.clip_candidates
UNION ALL SELECT 'artifacts',count(*) FROM public.artifacts
UNION ALL SELECT 'transcripts',count(*) FROM public.transcripts
UNION ALL SELECT 'events',count(*) FROM public.workflow_events
UNION ALL SELECT 'uploads',count(*) FROM public.youtube_uploads
UNION ALL SELECT 'analytics',count(*) FROM public.analytics_snapshots
UNION ALL SELECT 'checkpoints',count(*) FROM langgraph.checkpoints
UNION ALL SELECT 'checkpoint_blobs',count(*) FROM langgraph.checkpoint_blobs
UNION ALL SELECT 'checkpoint_writes',count(*) FROM langgraph.checkpoint_writes;
SELECT status,count(*) FROM public.sources GROUP BY status;
