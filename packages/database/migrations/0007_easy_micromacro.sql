ALTER TABLE "clip_candidates" ADD COLUMN "approved_preview_artifact_id" uuid;--> statement-breakpoint
ALTER TABLE "clip_candidates" ADD COLUMN "approved_preview_checksum" varchar(64);--> statement-breakpoint
WITH "latest_preview" AS (
    SELECT DISTINCT ON ("artifact"."clip_candidate_id")
           "artifact"."clip_candidate_id" AS "candidate_id",
           "artifact"."id",
           "artifact"."checksum"
    FROM "artifacts" AS "artifact"
    WHERE "artifact"."artifact_type" = 'preview_video'
      AND "artifact"."clip_candidate_id" IS NOT NULL
    ORDER BY "artifact"."clip_candidate_id", "artifact"."created_at" DESC,
             "artifact"."id" DESC
)
UPDATE "clip_candidates" AS "candidate"
SET "approved_preview_artifact_id" = "preview"."id",
    "approved_preview_checksum" = "preview"."checksum",
    "updated_at" = now()
FROM "latest_preview" AS "preview"
WHERE "candidate"."id" = "preview"."candidate_id"
  AND "candidate"."review_status" = 'approved';--> statement-breakpoint
ALTER TABLE "clip_candidates" ADD CONSTRAINT "clip_candidates_approval_preview_binding" CHECK ((
        "clip_candidates"."review_status" = 'approved'
        AND "clip_candidates"."approved_preview_artifact_id" IS NOT NULL
        AND "clip_candidates"."approved_preview_checksum" IS NOT NULL
      ) OR (
        "clip_candidates"."review_status" <> 'approved'
        AND "clip_candidates"."approved_preview_artifact_id" IS NULL
        AND "clip_candidates"."approved_preview_checksum" IS NULL
      ));--> statement-breakpoint
ALTER TABLE "clip_candidates" ADD CONSTRAINT "clip_candidates_approved_preview_checksum_hex" CHECK ("clip_candidates"."approved_preview_checksum" IS NULL OR "clip_candidates"."approved_preview_checksum" ~ '^[0-9a-f]{64}$');
