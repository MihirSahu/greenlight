CREATE TYPE "public"."review_status" AS ENUM('pending', 'approved', 'rejected');--> statement-breakpoint
CREATE TYPE "public"."source_status" AS ENUM('registered', 'processing', 'completed', 'failed');--> statement-breakpoint
CREATE TYPE "public"."upload_status" AS ENUM('awaiting_final_render', 'ready', 'uploading', 'private_processing', 'ready_to_publish', 'publishing', 'published', 'retryable', 'user_action_required', 'failed');--> statement-breakpoint
CREATE TYPE "public"."workflow_status" AS ENUM('runnable', 'running', 'waiting_for_review', 'retryable', 'user_action_required', 'paused', 'failed', 'completed');--> statement-breakpoint
CREATE TABLE "analytics_snapshots" (
	"id" bigserial PRIMARY KEY NOT NULL,
	"youtube_upload_id" uuid NOT NULL,
	"retrieved_at" timestamp with time zone DEFAULT now() NOT NULL,
	"metrics" jsonb DEFAULT '{}'::jsonb NOT NULL
);
--> statement-breakpoint
CREATE TABLE "artifacts" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_run_id" uuid NOT NULL,
	"source_id" uuid,
	"clip_candidate_id" uuid,
	"artifact_type" text NOT NULL,
	"path" text NOT NULL,
	"checksum" varchar(64) NOT NULL,
	"producing_stage" text NOT NULL,
	"configuration_hash" varchar(64) NOT NULL,
	"metadata" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"retained" boolean DEFAULT true NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "clip_candidates" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_run_id" uuid NOT NULL,
	"source_id" uuid NOT NULL,
	"ordinal" integer NOT NULL,
	"start_word_index" integer NOT NULL,
	"end_word_index" integer NOT NULL,
	"start_ms" bigint NOT NULL,
	"end_ms" bigint NOT NULL,
	"transcript_excerpt" text NOT NULL,
	"selection_reason" text NOT NULL,
	"hook" text NOT NULL,
	"topical_tags" jsonb DEFAULT '[]'::jsonb NOT NULL,
	"provenance" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"boundary_metadata" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"review_status" "review_status" DEFAULT 'pending' NOT NULL,
	"review_revision" integer DEFAULT 1 NOT NULL,
	"publication_authorized_at" timestamp with time zone,
	"publication_metadata" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"publication_metadata_revision" integer DEFAULT 1 NOT NULL,
	"render_configuration" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "clip_candidates_ordinal_nonnegative" CHECK ("clip_candidates"."ordinal" >= 0),
	CONSTRAINT "clip_candidates_word_range_valid" CHECK ("clip_candidates"."start_word_index" >= 0 AND "clip_candidates"."end_word_index" > "clip_candidates"."start_word_index"),
	CONSTRAINT "clip_candidates_time_range_valid" CHECK ("clip_candidates"."start_ms" >= 0 AND "clip_candidates"."end_ms" > "clip_candidates"."start_ms")
);
--> statement-breakpoint
CREATE TABLE "settings" (
	"key" text PRIMARY KEY NOT NULL,
	"value" jsonb NOT NULL,
	"revision" integer DEFAULT 1 NOT NULL,
	"updated_by" text DEFAULT 'operator' NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "settings_revision_positive" CHECK ("settings"."revision" > 0)
);
--> statement-breakpoint
CREATE TABLE "sources" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"content_hash" varchar(64) NOT NULL,
	"original_path" text NOT NULL,
	"file_size_bytes" bigint NOT NULL,
	"modified_at" timestamp with time zone NOT NULL,
	"technical_metadata" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"status" "source_status" DEFAULT 'registered' NOT NULL,
	"ownership_acknowledged_at" timestamp with time zone NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "sources_content_hash_hex" CHECK ("sources"."content_hash" ~ '^[0-9a-f]{64}$'),
	CONSTRAINT "sources_file_size_positive" CHECK ("sources"."file_size_bytes" > 0)
);
--> statement-breakpoint
CREATE TABLE "transcripts" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_run_id" uuid NOT NULL,
	"source_id" uuid NOT NULL,
	"provider" text NOT NULL,
	"model" text NOT NULL,
	"configuration_hash" varchar(64) NOT NULL,
	"language" text,
	"duration_ms" bigint,
	"artifact_path" text NOT NULL,
	"checksum" varchar(64) NOT NULL,
	"word_count" integer,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "workflow_events" (
	"id" bigserial PRIMARY KEY NOT NULL,
	"workflow_run_id" uuid NOT NULL,
	"source_id" uuid NOT NULL,
	"clip_candidate_id" uuid,
	"graph_node" text,
	"event_type" text NOT NULL,
	"actor" text DEFAULT 'system' NOT NULL,
	"payload" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"occurred_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
CREATE TABLE "workflow_runs" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"source_id" uuid NOT NULL,
	"thread_id" text NOT NULL,
	"graph_version" text NOT NULL,
	"config_revision" integer NOT NULL,
	"status" "workflow_status" DEFAULT 'runnable' NOT NULL,
	"current_node" text,
	"attempt_count" integer DEFAULT 0 NOT NULL,
	"requested_at" timestamp with time zone DEFAULT now() NOT NULL,
	"ready_at" timestamp with time zone DEFAULT now(),
	"started_at" timestamp with time zone,
	"finished_at" timestamp with time zone,
	"pause_requested_at" timestamp with time zone,
	"last_checkpoint_id" text,
	"error" text,
	"state_revision" integer DEFAULT 1 NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "workflow_runs_config_revision_positive" CHECK ("workflow_runs"."config_revision" > 0),
	CONSTRAINT "workflow_runs_attempt_count_nonnegative" CHECK ("workflow_runs"."attempt_count" >= 0),
	CONSTRAINT "workflow_runs_state_revision_positive" CHECK ("workflow_runs"."state_revision" > 0)
);
--> statement-breakpoint
CREATE TABLE "youtube_uploads" (
	"id" uuid PRIMARY KEY DEFAULT gen_random_uuid() NOT NULL,
	"workflow_run_id" uuid NOT NULL,
	"clip_candidate_id" uuid NOT NULL,
	"final_artifact_id" uuid NOT NULL,
	"status" "upload_status" DEFAULT 'awaiting_final_render' NOT NULL,
	"ready_at" timestamp with time zone,
	"youtube_video_id" text,
	"idempotency_key" varchar(128) NOT NULL,
	"resumable_session_uri_ciphertext" text,
	"response_metadata" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"published_at" timestamp with time zone,
	"last_reconciled_at" timestamp with time zone,
	"error" text,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
--> statement-breakpoint
ALTER TABLE "analytics_snapshots" ADD CONSTRAINT "analytics_snapshots_youtube_upload_id_youtube_uploads_id_fk" FOREIGN KEY ("youtube_upload_id") REFERENCES "public"."youtube_uploads"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "artifacts" ADD CONSTRAINT "artifacts_workflow_run_id_workflow_runs_id_fk" FOREIGN KEY ("workflow_run_id") REFERENCES "public"."workflow_runs"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "artifacts" ADD CONSTRAINT "artifacts_source_id_sources_id_fk" FOREIGN KEY ("source_id") REFERENCES "public"."sources"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "artifacts" ADD CONSTRAINT "artifacts_clip_candidate_id_clip_candidates_id_fk" FOREIGN KEY ("clip_candidate_id") REFERENCES "public"."clip_candidates"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "clip_candidates" ADD CONSTRAINT "clip_candidates_workflow_run_id_workflow_runs_id_fk" FOREIGN KEY ("workflow_run_id") REFERENCES "public"."workflow_runs"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "clip_candidates" ADD CONSTRAINT "clip_candidates_source_id_sources_id_fk" FOREIGN KEY ("source_id") REFERENCES "public"."sources"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "transcripts" ADD CONSTRAINT "transcripts_workflow_run_id_workflow_runs_id_fk" FOREIGN KEY ("workflow_run_id") REFERENCES "public"."workflow_runs"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "transcripts" ADD CONSTRAINT "transcripts_source_id_sources_id_fk" FOREIGN KEY ("source_id") REFERENCES "public"."sources"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "workflow_events" ADD CONSTRAINT "workflow_events_workflow_run_id_workflow_runs_id_fk" FOREIGN KEY ("workflow_run_id") REFERENCES "public"."workflow_runs"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "workflow_events" ADD CONSTRAINT "workflow_events_source_id_sources_id_fk" FOREIGN KEY ("source_id") REFERENCES "public"."sources"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "workflow_events" ADD CONSTRAINT "workflow_events_clip_candidate_id_clip_candidates_id_fk" FOREIGN KEY ("clip_candidate_id") REFERENCES "public"."clip_candidates"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "workflow_runs" ADD CONSTRAINT "workflow_runs_source_id_sources_id_fk" FOREIGN KEY ("source_id") REFERENCES "public"."sources"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "youtube_uploads" ADD CONSTRAINT "youtube_uploads_workflow_run_id_workflow_runs_id_fk" FOREIGN KEY ("workflow_run_id") REFERENCES "public"."workflow_runs"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "youtube_uploads" ADD CONSTRAINT "youtube_uploads_clip_candidate_id_clip_candidates_id_fk" FOREIGN KEY ("clip_candidate_id") REFERENCES "public"."clip_candidates"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
ALTER TABLE "youtube_uploads" ADD CONSTRAINT "youtube_uploads_final_artifact_id_artifacts_id_fk" FOREIGN KEY ("final_artifact_id") REFERENCES "public"."artifacts"("id") ON DELETE restrict ON UPDATE no action;--> statement-breakpoint
CREATE UNIQUE INDEX "analytics_snapshots_upload_time_unique" ON "analytics_snapshots" USING btree ("youtube_upload_id","retrieved_at");--> statement-breakpoint
CREATE UNIQUE INDEX "artifacts_identity_unique" ON "artifacts" USING btree ("workflow_run_id","artifact_type","configuration_hash","path");--> statement-breakpoint
CREATE UNIQUE INDEX "clip_candidates_run_ordinal_unique" ON "clip_candidates" USING btree ("workflow_run_id","ordinal");--> statement-breakpoint
CREATE UNIQUE INDEX "sources_content_hash_unique" ON "sources" USING btree ("content_hash");--> statement-breakpoint
CREATE UNIQUE INDEX "transcripts_run_config_unique" ON "transcripts" USING btree ("workflow_run_id","configuration_hash");--> statement-breakpoint
CREATE INDEX "workflow_events_run_time_idx" ON "workflow_events" USING btree ("workflow_run_id","occurred_at");--> statement-breakpoint
CREATE UNIQUE INDEX "workflow_runs_thread_id_unique" ON "workflow_runs" USING btree ("thread_id");--> statement-breakpoint
CREATE INDEX "workflow_runs_dispatch_idx" ON "workflow_runs" USING btree ("status","ready_at","requested_at");--> statement-breakpoint
CREATE INDEX "workflow_runs_source_idx" ON "workflow_runs" USING btree ("source_id","requested_at");--> statement-breakpoint
CREATE UNIQUE INDEX "youtube_uploads_candidate_unique" ON "youtube_uploads" USING btree ("clip_candidate_id");--> statement-breakpoint
CREATE UNIQUE INDEX "youtube_uploads_idempotency_unique" ON "youtube_uploads" USING btree ("idempotency_key");--> statement-breakpoint
CREATE UNIQUE INDEX "youtube_uploads_video_id_unique" ON "youtube_uploads" USING btree ("youtube_video_id") WHERE "youtube_uploads"."youtube_video_id" IS NOT NULL;--> statement-breakpoint
CREATE INDEX "youtube_uploads_dispatch_idx" ON "youtube_uploads" USING btree ("status","ready_at");