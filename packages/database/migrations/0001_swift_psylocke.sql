CREATE TABLE "configuration_snapshots" (
	"revision" integer PRIMARY KEY NOT NULL,
	"values" jsonb DEFAULT '{}'::jsonb NOT NULL,
	"created_by" text DEFAULT 'operator' NOT NULL,
	"created_at" timestamp with time zone DEFAULT now() NOT NULL,
	CONSTRAINT "configuration_snapshots_revision_positive" CHECK ("configuration_snapshots"."revision" > 0)
);
--> statement-breakpoint
INSERT INTO "configuration_snapshots" ("revision", "values", "created_by")
VALUES (1, '{}'::jsonb, 'system');
--> statement-breakpoint
CREATE FUNCTION "prevent_configuration_snapshot_mutation"() RETURNS trigger AS $$
BEGIN
	RAISE EXCEPTION 'configuration snapshots are immutable';
END;
$$ LANGUAGE plpgsql;
--> statement-breakpoint
CREATE TRIGGER "configuration_snapshots_immutable"
BEFORE UPDATE OR DELETE ON "configuration_snapshots"
FOR EACH ROW EXECUTE FUNCTION "prevent_configuration_snapshot_mutation"();
--> statement-breakpoint
ALTER TABLE "workflow_runs" ADD CONSTRAINT "workflow_runs_config_revision_configuration_snapshots_revision_fk" FOREIGN KEY ("config_revision") REFERENCES "public"."configuration_snapshots"("revision") ON DELETE restrict ON UPDATE restrict;
