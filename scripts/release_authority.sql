-- writer.py takes a single bigint advisory lock. PostgreSQL exposes its
-- unsigned high and low halves separately, with objsubid = 1.
SELECT count(*) FILTER (WHERE mode = 'ExclusiveLock'),
       (SELECT md5(coalesce(jsonb_agg(g ORDER BY grant_id)::text, '[]'))
          FROM public.hosted_execution_grants g)
  FROM pg_locks
 WHERE locktype = 'advisory' AND granted AND objsubid = 1
   AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
   AND classid::bigint = ((hashtext('kite-writer')::bigint >> 32) & 4294967295)
   AND objid::bigint = (hashtext('kite-writer')::bigint & 4294967295);
