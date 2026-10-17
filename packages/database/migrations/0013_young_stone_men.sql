ALTER TABLE "youtube_uploads" ALTER COLUMN "final_artifact_id" DROP NOT NULL;--> statement-breakpoint
ALTER TABLE "youtube_uploads" ADD COLUMN "execution_fence" bigint;