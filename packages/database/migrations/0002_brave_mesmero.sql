ALTER TABLE "workflow_runs" ADD COLUMN "execution_fence" bigint;--> statement-breakpoint
UPDATE "workflow_runs"
SET "status" = CASE
        WHEN "pause_requested_at" IS NOT NULL THEN 'paused'::workflow_status
        ELSE 'runnable'::workflow_status
    END,
    "ready_at" = CASE
        WHEN "pause_requested_at" IS NOT NULL THEN NULL
        ELSE COALESCE("ready_at", "requested_at")
    END,
    "pause_requested_at" = NULL,
    "state_revision" = "state_revision" + 1,
    "updated_at" = now()
WHERE "status" = 'running'::workflow_status;--> statement-breakpoint
ALTER TABLE "workflow_runs" ADD CONSTRAINT "workflow_runs_running_requires_execution_fence" CHECK ("workflow_runs"."status" <> 'running' OR "workflow_runs"."execution_fence" IS NOT NULL);
