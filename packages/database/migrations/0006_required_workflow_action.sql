ALTER TABLE "workflow_runs" ADD COLUMN "required_action" text;
UPDATE "workflow_runs"
SET "required_action" = 'retry'
WHERE "status" = 'user_action_required';
