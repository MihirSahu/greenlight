import { sql } from "drizzle-orm";
import {
  bigint,
  bigserial,
  boolean,
  check,
  index,
  integer,
  jsonb,
  pgEnum,
  pgTable,
  text,
  timestamp,
  uniqueIndex,
  uuid,
  varchar,
} from "drizzle-orm/pg-core";

const timestamps = {
  createdAt: timestamp("created_at", { withTimezone: true })
    .notNull()
    .defaultNow(),
  updatedAt: timestamp("updated_at", { withTimezone: true })
    .notNull()
    .defaultNow(),
};

export const sourceStatus = pgEnum("source_status", [
  "registered",
  "processing",
  "completed",
  "failed",
]);

export const workflowStatus = pgEnum("workflow_status", [
  "runnable",
  "running",
  "waiting_for_review",
  "retryable",
  "user_action_required",
  "paused",
  "failed",
  "completed",
]);

export const reviewStatus = pgEnum("review_status", [
  "pending",
  "approved",
  "rejected",
]);

export const uploadStatus = pgEnum("upload_status", [
  "awaiting_final_render",
  "ready",
  "uploading",
  "private_processing",
  "ready_to_publish",
  "publishing",
  "published",
  "retryable",
  "user_action_required",
  "failed",
  "skipped",
]);

export const workflowControls = pgTable("workflow_controls", {
  id: text("id").primaryKey().default("global"),
  processingPaused: boolean("processing_paused").notNull().default(false),
  pausedAt: timestamp("paused_at", { withTimezone: true }),
  ...timestamps,
});

export const sources = pgTable(
  "sources",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    contentHash: varchar("content_hash", { length: 64 }).notNull(),
    originalPath: text("original_path").notNull(),
    fileAvailable: boolean("file_available").notNull().default(true),
    fileSizeBytes: bigint("file_size_bytes", { mode: "bigint" }).notNull(),
    modifiedAt: timestamp("modified_at", { withTimezone: true }).notNull(),
    technicalMetadata: jsonb("technical_metadata")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    status: sourceStatus("status").notNull().default("registered"),
    ownershipAcknowledgedAt: timestamp("ownership_acknowledged_at", {
      withTimezone: true,
    }).notNull(),
    ...timestamps,
  },
  (table) => [
    uniqueIndex("sources_content_hash_unique").on(table.contentHash),
    check(
      "sources_content_hash_hex",
      sql`${table.contentHash} ~ '^[0-9a-f]{64}$'`,
    ),
    check("sources_file_size_positive", sql`${table.fileSizeBytes} > 0`),
  ],
);

export const configurationSnapshots = pgTable(
  "configuration_snapshots",
  {
    revision: integer("revision").primaryKey(),
    values: jsonb("values")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    createdBy: text("created_by").notNull().default("operator"),
    createdAt: timestamp("created_at", { withTimezone: true })
      .notNull()
      .defaultNow(),
  },
  (table) => [
    check(
      "configuration_snapshots_revision_positive",
      sql`${table.revision} > 0`,
    ),
  ],
);

export const workflowRuns = pgTable(
  "workflow_runs",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    sourceId: uuid("source_id")
      .notNull()
      .references(() => sources.id, { onDelete: "restrict" }),
    threadId: text("thread_id").notNull(),
    graphVersion: text("graph_version").notNull(),
    configRevision: integer("config_revision")
      .notNull()
      .references(() => configurationSnapshots.revision, {
        onDelete: "restrict",
        onUpdate: "restrict",
      }),
    effectiveConfiguration: jsonb("effective_configuration")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    executionFence: bigint("execution_fence", { mode: "bigint" }),
    pendingResumePayload: jsonb("pending_resume_payload").$type<
      Record<string, unknown>
    >(),
    requiredAction: text("required_action"),
    status: workflowStatus("status").notNull().default("runnable"),
    currentNode: text("current_node"),
    attemptCount: integer("attempt_count").notNull().default(0),
    requestedAt: timestamp("requested_at", { withTimezone: true })
      .notNull()
      .defaultNow(),
    readyAt: timestamp("ready_at", { withTimezone: true }).defaultNow(),
    startedAt: timestamp("started_at", { withTimezone: true }),
    finishedAt: timestamp("finished_at", { withTimezone: true }),
    pauseRequestedAt: timestamp("pause_requested_at", { withTimezone: true }),
    lastCheckpointId: text("last_checkpoint_id"),
    error: text("error"),
    stateRevision: integer("state_revision").notNull().default(1),
    ...timestamps,
  },
  (table) => [
    uniqueIndex("workflow_runs_thread_id_unique").on(table.threadId),
    index("workflow_runs_dispatch_idx").on(
      table.status,
      table.readyAt,
      table.requestedAt,
    ),
    index("workflow_runs_source_idx").on(table.sourceId, table.requestedAt),
    check(
      "workflow_runs_config_revision_positive",
      sql`${table.configRevision} > 0`,
    ),
    check(
      "workflow_runs_attempt_count_nonnegative",
      sql`${table.attemptCount} >= 0`,
    ),
    check(
      "workflow_runs_state_revision_positive",
      sql`${table.stateRevision} > 0`,
    ),
    check(
      "workflow_runs_running_requires_execution_fence",
      sql`${table.status} <> 'running' OR ${table.executionFence} IS NOT NULL`,
    ),
  ],
);

export const workflowOperationClaims = pgTable("workflow_operation_claims", {
  operationName: text("operation_name").primaryKey(),
  operationType: text("operation_type").notNull(),
  executionFence: bigint("execution_fence", { mode: "bigint" }).notNull(),
  claimedAt: timestamp("claimed_at", { withTimezone: true })
    .notNull()
    .defaultNow(),
});

export const transcripts = pgTable(
  "transcripts",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    workflowRunId: uuid("workflow_run_id")
      .notNull()
      .references(() => workflowRuns.id, { onDelete: "restrict" }),
    sourceId: uuid("source_id")
      .notNull()
      .references(() => sources.id, { onDelete: "restrict" }),
    provider: text("provider").notNull(),
    model: text("model").notNull(),
    configurationHash: varchar("configuration_hash", { length: 64 }).notNull(),
    language: text("language"),
    durationMs: bigint("duration_ms", { mode: "bigint" }),
    artifactPath: text("artifact_path").notNull(),
    checksum: varchar("checksum", { length: 64 }).notNull(),
    wordCount: integer("word_count"),
    ...timestamps,
  },
  (table) => [
    uniqueIndex("transcripts_run_config_unique").on(
      table.workflowRunId,
      table.configurationHash,
    ),
  ],
);

export const clipCandidates = pgTable(
  "clip_candidates",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    workflowRunId: uuid("workflow_run_id")
      .notNull()
      .references(() => workflowRuns.id, { onDelete: "restrict" }),
    sourceId: uuid("source_id")
      .notNull()
      .references(() => sources.id, { onDelete: "restrict" }),
    transcriptId: uuid("transcript_id")
      .notNull()
      .references(() => transcripts.id, { onDelete: "restrict" }),
    ordinal: integer("ordinal").notNull(),
    startWordIndex: integer("start_word_index").notNull(),
    endWordIndex: integer("end_word_index").notNull(),
    startMs: bigint("start_ms", { mode: "bigint" }).notNull(),
    endMs: bigint("end_ms", { mode: "bigint" }).notNull(),
    transcriptExcerpt: text("transcript_excerpt").notNull(),
    selectionReason: text("selection_reason").notNull(),
    hook: text("hook").notNull(),
    topicalTags: jsonb("topical_tags").$type<string[]>().notNull().default([]),
    provenance: jsonb("provenance")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    boundaryMetadata: jsonb("boundary_metadata")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    reviewStatus: reviewStatus("review_status").notNull().default("pending"),
    reviewRevision: integer("review_revision").notNull().default(1),
    approvedPreviewArtifactId: uuid("approved_preview_artifact_id"),
    approvedPreviewChecksum: varchar("approved_preview_checksum", {
      length: 64,
    }),
    publicationAuthorizedAt: timestamp("publication_authorized_at", {
      withTimezone: true,
    }),
    publicationMetadata: jsonb("publication_metadata")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    publicationMetadataRevision: integer("publication_metadata_revision")
      .notNull()
      .default(1),
    renderConfiguration: jsonb("render_configuration")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    ...timestamps,
  },
  (table) => [
    uniqueIndex("clip_candidates_run_ordinal_unique").on(
      table.workflowRunId,
      table.ordinal,
    ),
    check("clip_candidates_ordinal_nonnegative", sql`${table.ordinal} >= 0`),
    check(
      "clip_candidates_word_range_valid",
      sql`${table.startWordIndex} >= 0 AND ${table.endWordIndex} > ${table.startWordIndex}`,
    ),
    check(
      "clip_candidates_time_range_valid",
      sql`${table.startMs} >= 0 AND ${table.endMs} > ${table.startMs}`,
    ),
    check(
      "clip_candidates_approval_preview_binding",
      sql`(
        ${table.reviewStatus} = 'approved'
        AND ${table.approvedPreviewArtifactId} IS NOT NULL
        AND ${table.approvedPreviewChecksum} IS NOT NULL
      ) OR (
        ${table.reviewStatus} <> 'approved'
        AND ${table.approvedPreviewArtifactId} IS NULL
        AND ${table.approvedPreviewChecksum} IS NULL
      )`,
    ),
    check(
      "clip_candidates_approved_preview_checksum_hex",
      sql`${table.approvedPreviewChecksum} IS NULL OR ${table.approvedPreviewChecksum} ~ '^[0-9a-f]{64}$'`,
    ),
  ],
);

export const artifacts = pgTable(
  "artifacts",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    workflowRunId: uuid("workflow_run_id")
      .notNull()
      .references(() => workflowRuns.id, { onDelete: "restrict" }),
    sourceId: uuid("source_id").references(() => sources.id, {
      onDelete: "restrict",
    }),
    clipCandidateId: uuid("clip_candidate_id").references(
      () => clipCandidates.id,
      {
        onDelete: "restrict",
      },
    ),
    artifactType: text("artifact_type").notNull(),
    path: text("path").notNull(),
    checksum: varchar("checksum", { length: 64 }).notNull(),
    producingStage: text("producing_stage").notNull(),
    configurationHash: varchar("configuration_hash", { length: 64 }).notNull(),
    metadata: jsonb("metadata")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    retained: boolean("retained").notNull().default(true),
    ...timestamps,
  },
  (table) => [
    uniqueIndex("artifacts_identity_unique").on(
      table.workflowRunId,
      table.artifactType,
      table.configurationHash,
      table.path,
    ),
  ],
);

export const workflowEvents = pgTable(
  "workflow_events",
  {
    id: bigserial("id", { mode: "number" }).primaryKey(),
    workflowRunId: uuid("workflow_run_id")
      .notNull()
      .references(() => workflowRuns.id, { onDelete: "restrict" }),
    sourceId: uuid("source_id")
      .notNull()
      .references(() => sources.id, { onDelete: "restrict" }),
    clipCandidateId: uuid("clip_candidate_id").references(
      () => clipCandidates.id,
      {
        onDelete: "restrict",
      },
    ),
    graphNode: text("graph_node"),
    eventType: text("event_type").notNull(),
    actor: text("actor").notNull().default("system"),
    payload: jsonb("payload")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    occurredAt: timestamp("occurred_at", { withTimezone: true })
      .notNull()
      .defaultNow(),
  },
  (table) => [
    index("workflow_events_run_time_idx").on(
      table.workflowRunId,
      table.occurredAt,
    ),
  ],
);

export const youtubeUploads = pgTable(
  "youtube_uploads",
  {
    id: uuid("id").primaryKey().defaultRandom(),
    workflowRunId: uuid("workflow_run_id")
      .notNull()
      .references(() => workflowRuns.id, { onDelete: "restrict" }),
    clipCandidateId: uuid("clip_candidate_id")
      .notNull()
      .references(() => clipCandidates.id, { onDelete: "restrict" }),
    finalArtifactId: uuid("final_artifact_id").references(() => artifacts.id, {
      onDelete: "restrict",
    }),
    executionFence: bigint("execution_fence", { mode: "bigint" }),
    status: uploadStatus("status").notNull().default("awaiting_final_render"),
    readyAt: timestamp("ready_at", { withTimezone: true }),
    youtubeVideoId: text("youtube_video_id"),
    idempotencyKey: varchar("idempotency_key", { length: 128 }).notNull(),
    resumableSessionUriCiphertext: text("resumable_session_uri_ciphertext"),
    responseMetadata: jsonb("response_metadata")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    publishedAt: timestamp("published_at", { withTimezone: true }),
    lastReconciledAt: timestamp("last_reconciled_at", { withTimezone: true }),
    viewingAvailability: jsonb("viewing_availability")
      .$type<Record<string, unknown>>()
      .notNull()
      .default({}),
    availabilityCheckAfter: timestamp("availability_check_after", {
      withTimezone: true,
    })
      .notNull()
      .defaultNow(),
    availabilityCheckToken: uuid("availability_check_token"),
    error: text("error"),
    ...timestamps,
  },
  (table) => [
    uniqueIndex("youtube_uploads_candidate_unique").on(table.clipCandidateId),
    uniqueIndex("youtube_uploads_idempotency_unique").on(table.idempotencyKey),
    uniqueIndex("youtube_uploads_video_id_unique")
      .on(table.youtubeVideoId)
      .where(sql`${table.youtubeVideoId} IS NOT NULL`),
    index("youtube_uploads_dispatch_idx").on(table.status, table.readyAt),
    index("youtube_uploads_availability_idx").on(table.availabilityCheckAfter),
  ],
);

export const youtubeOauthCredentials = pgTable("youtube_oauth_credentials", {
  id: text("id").primaryKey().default("default"),
  refreshTokenCiphertext: text("refresh_token_ciphertext"),
  scopes: jsonb("scopes").$type<string[]>().notNull().default([]),
  channelId: text("channel_id"),
  channelTitle: text("channel_title"),
  oauthStateHash: varchar("oauth_state_hash", { length: 64 }),
  oauthStateExpiresAt: timestamp("oauth_state_expires_at", {
    withTimezone: true,
  }),
  connectedAt: timestamp("connected_at", { withTimezone: true }),
  ...timestamps,
});

export const analyticsSnapshots = pgTable(
  "analytics_snapshots",
  {
    id: bigserial("id", { mode: "number" }).primaryKey(),
    youtubeUploadId: uuid("youtube_upload_id")
      .notNull()
      .references(() => youtubeUploads.id, { onDelete: "restrict" }),
    retrievedAt: timestamp("retrieved_at", { withTimezone: true })
      .notNull()
      .defaultNow(),
    metrics: jsonb("metrics")
      .$type<Record<string, number | null>>()
      .notNull()
      .default({}),
  },
  (table) => [
    uniqueIndex("analytics_snapshots_upload_time_unique").on(
      table.youtubeUploadId,
      table.retrievedAt,
    ),
  ],
);

export const settings = pgTable(
  "settings",
  {
    key: text("key").primaryKey(),
    value: jsonb("value").$type<unknown>().notNull(),
    revision: integer("revision").notNull().default(1),
    updatedBy: text("updated_by").notNull().default("operator"),
    ...timestamps,
  },
  (table) => [check("settings_revision_positive", sql`${table.revision} > 0`)],
);
