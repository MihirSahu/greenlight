CREATE TABLE "workflow_operation_claims" (
	"operation_name" text PRIMARY KEY NOT NULL,
	"operation_type" text NOT NULL,
	"execution_fence" bigint NOT NULL,
	"claimed_at" timestamp with time zone DEFAULT now() NOT NULL
);
