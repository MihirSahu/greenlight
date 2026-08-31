import { readFileSync, readdirSync } from "node:fs";

import { describe, expect, it } from "vitest";

const migrationsDirectory = new URL("../migrations/", import.meta.url);
const migrationSql = readdirSync(migrationsDirectory)
  .filter((name) => name.endsWith(".sql"))
  .sort()
  .map((name) => readFileSync(new URL(name, migrationsDirectory), "utf8"))
  .join("\n");

describe("configuration snapshot migration", () => {
  it("seeds, protects, and references immutable snapshots", () => {
    expect(migrationSql).toContain('CREATE TABLE "configuration_snapshots"');
    expect(migrationSql).toContain(
      'CREATE TRIGGER "configuration_snapshots_immutable"',
    );
    expect(migrationSql).toContain(
      'FOREIGN KEY ("config_revision") REFERENCES "public"."configuration_snapshots"("revision")',
    );
    expect(migrationSql).toContain(
      'INSERT INTO "configuration_snapshots" ("revision", "values", "created_by")',
    );
  });

  it("persists the workflow execution fence", () => {
    expect(migrationSql).toContain(
      'ALTER TABLE "workflow_runs" ADD COLUMN "execution_fence" bigint',
    );
    expect(migrationSql).toContain(
      'CONSTRAINT "workflow_runs_running_requires_execution_fence"',
    );
  });

  it("persists pending checkpoint resume commands", () => {
    expect(migrationSql).toContain(
      'ALTER TABLE "workflow_runs" ADD COLUMN "pending_resume_payload" jsonb',
    );
  });

  it("persists the exact operator action required by an interrupted run", () => {
    expect(migrationSql).toContain(
      'ALTER TABLE "workflow_runs" ADD COLUMN "required_action" text',
    );
  });

  it("copies effective configuration into each immutable run", () => {
    expect(migrationSql).toContain(
      'ALTER TABLE "workflow_runs" ADD COLUMN "effective_configuration" jsonb',
    );
  });

  it("persists ownership for media operations without workflow rows", () => {
    expect(migrationSql).toContain('CREATE TABLE "workflow_operation_claims"');
    expect(migrationSql).toContain('"execution_fence" bigint NOT NULL');
  });

  it("requires approved candidates to bind the exact reviewed preview", () => {
    expect(migrationSql).toContain(
      'ADD COLUMN "approved_preview_artifact_id" uuid',
    );
    expect(migrationSql).toContain(
      'ADD COLUMN "approved_preview_checksum" varchar(64)',
    );
    expect(migrationSql).toContain(
      'CONSTRAINT "clip_candidates_approval_preview_binding"',
    );
    expect(migrationSql).toContain(
      '"candidate"."review_status" = \'approved\'',
    );
    expect(migrationSql).toContain(
      'ORDER BY "artifact"."clip_candidate_id", "artifact"."created_at" DESC',
    );
    expect(migrationSql).not.toContain("SET \"review_status\" = 'pending'");
  });

  it("binds each candidate to the transcript used for its analysis", () => {
    expect(migrationSql).toContain(
      'ALTER TABLE "clip_candidates" ADD COLUMN "transcript_id" uuid',
    );
    expect(migrationSql).toContain('"chunks"."metadata" ->> \'transcriptId\'');
    expect(migrationSql).toContain('ALTER COLUMN "transcript_id" SET NOT NULL');
    expect(migrationSql).toContain(
      'FOREIGN KEY ("transcript_id") REFERENCES "public"."transcripts"("id")',
    );
  });

  it("adds protected YouTube connection state", () => {
    expect(migrationSql).toContain('CREATE TABLE "youtube_oauth_credentials"');
    expect(migrationSql).toContain('"refresh_token_ciphertext" text');
    expect(migrationSql).toContain('"oauth_state_hash" varchar(64)');
  });

  it("persists global pause and terminal publication resolution", () => {
    expect(migrationSql).toContain('CREATE TABLE "workflow_controls"');
    expect(migrationSql).toContain('"processing_paused" boolean');
    expect(migrationSql).toContain(
      'ALTER TYPE "public"."upload_status" ADD VALUE \'skipped\'',
    );
  });
});
