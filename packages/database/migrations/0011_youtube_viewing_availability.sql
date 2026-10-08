ALTER TABLE "youtube_uploads" ADD COLUMN "viewing_availability" jsonb DEFAULT '{}'::jsonb NOT NULL;--> statement-breakpoint
ALTER TABLE "youtube_uploads" ADD COLUMN "availability_check_after" timestamp with time zone DEFAULT now() NOT NULL;--> statement-breakpoint
ALTER TABLE "youtube_uploads" ADD COLUMN "availability_check_token" uuid;--> statement-breakpoint
CREATE INDEX "youtube_uploads_availability_idx" ON "youtube_uploads" USING btree ("availability_check_after");