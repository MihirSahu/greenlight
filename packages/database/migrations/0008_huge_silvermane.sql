ALTER TABLE "clip_candidates" ADD COLUMN "transcript_id" uuid;--> statement-breakpoint
WITH "candidate_transcripts" AS (
    SELECT DISTINCT ON ("candidate"."id")
           "candidate"."id" AS "candidate_id",
           ("chunks"."metadata" ->> 'transcriptId')::uuid AS "transcript_id"
    FROM "clip_candidates" AS "candidate"
    JOIN "artifacts" AS "manifest"
      ON "manifest"."workflow_run_id" = "candidate"."workflow_run_id"
     AND "manifest"."artifact_type" = 'candidate_manifest'
     AND "manifest"."path" = "candidate"."provenance" ->> 'candidateManifestArtifactPath'
    JOIN "artifacts" AS "chunks"
      ON "chunks"."workflow_run_id" = "candidate"."workflow_run_id"
     AND "chunks"."artifact_type" = 'transcript_chunks'
     AND "chunks"."configuration_hash" = "manifest"."configuration_hash"
    WHERE "chunks"."metadata" ->> 'transcriptId' IS NOT NULL
    ORDER BY "candidate"."id", "chunks"."created_at" DESC, "chunks"."id" DESC
)
UPDATE "clip_candidates" AS "candidate"
SET "transcript_id" = "binding"."transcript_id",
    "updated_at" = now()
FROM "candidate_transcripts" AS "binding"
WHERE "candidate"."id" = "binding"."candidate_id";--> statement-breakpoint
ALTER TABLE "clip_candidates" ALTER COLUMN "transcript_id" SET NOT NULL;--> statement-breakpoint
ALTER TABLE "clip_candidates" ADD CONSTRAINT "clip_candidates_transcript_id_transcripts_id_fk" FOREIGN KEY ("transcript_id") REFERENCES "public"."transcripts"("id") ON DELETE restrict ON UPDATE no action;
