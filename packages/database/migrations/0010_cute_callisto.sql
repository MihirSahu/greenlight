ALTER TYPE "public"."upload_status" ADD VALUE 'skipped';--> statement-breakpoint
CREATE TABLE "workflow_controls" (
	"id" text PRIMARY KEY DEFAULT 'global' NOT NULL,
	"processing_paused" boolean DEFAULT false NOT NULL,
	"paused_at" timestamp with time zone,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	"updated_at" timestamp with time zone DEFAULT now() NOT NULL
);
