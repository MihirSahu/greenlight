import { z } from "zod";

export const workflowStatusSchema = z.enum([
  "runnable",
  "running",
  "waiting_for_review",
  "retryable",
  "user_action_required",
  "paused",
  "failed",
  "completed",
]);

export type WorkflowStatus = z.infer<typeof workflowStatusSchema>;

export const workflowRunSchema = z.object({
  id: z.string().uuid(),
  sourceId: z.string().uuid(),
  threadId: z.string().min(1),
  graphVersion: z.string().min(1),
  configRevision: z.number().int().positive(),
  status: workflowStatusSchema,
  currentNode: z.string().nullable(),
  attemptCount: z.number().int().nonnegative(),
  requestedAt: z.iso.datetime(),
  readyAt: z.iso.datetime().nullable(),
  startedAt: z.iso.datetime().nullable(),
  finishedAt: z.iso.datetime().nullable(),
  error: z.string().nullable(),
  requiredAction: z.enum(["confirm_candidate_volume", "retry"]).nullable(),
});

export type WorkflowRun = z.infer<typeof workflowRunSchema>;

export const workflowRunListSchema = z.object({
  items: z.array(workflowRunSchema),
  total: z.number().int().nonnegative(),
});

export const createWorkflowRunRequestSchema = z.object({
  configRevision: z.number().int().positive(),
});

export const workflowActionSchema = z.enum([
  "pause",
  "resume",
  "retry",
  "complete_review",
  "confirm_candidate_volume",
]);

export type WorkflowAction = z.infer<typeof workflowActionSchema>;

export const workflowActionRequestSchema = z.object({
  action: workflowActionSchema,
  candidateHardCeiling: z.number().int().positive().optional(),
});

export type WorkflowActionRequest = z.infer<typeof workflowActionRequestSchema>;

export const healthSchema = z.object({
  service: z.string(),
  status: z.enum(["ok", "degraded", "unavailable"]),
  version: z.string(),
  database: z.enum(["ok", "unavailable"]).nullable().optional(),
  executor: z
    .object({
      enabled: z.boolean(),
      running: z.boolean(),
      activeRunId: z.string().uuid().nullable(),
      lockHeld: z.boolean(),
      globalPaused: z.boolean(),
    })
    .nullable()
    .optional(),
  detail: z.string().nullable().optional(),
});

export type Health = z.infer<typeof healthSchema>;

export const workflowControlSchema = z.object({
  processingPaused: z.boolean(),
  pausedAt: z.iso.datetime().nullable(),
  updatedAt: z.iso.datetime(),
});

export type WorkflowControl = z.infer<typeof workflowControlSchema>;

export const updateWorkflowControlSchema = z.object({
  processingPaused: z.boolean(),
});

export const publicationActionSchema = z.object({
  action: z.enum(["skip", "retry"]),
});

export const sourceSchema = z.object({
  id: z.string().uuid(),
  contentHash: z.string().regex(/^[0-9a-f]{64}$/),
  originalPath: z.string().min(1),
  fileSizeBytes: z.string().regex(/^\d+$/),
  modifiedAt: z.iso.datetime(),
  technicalMetadata: z.record(z.string(), z.unknown()),
  status: z.enum(["registered", "processing", "completed", "failed"]),
  activeRunStatus: workflowStatusSchema.nullable(),
  ownershipAcknowledgedAt: z.iso.datetime(),
  workflowRunCount: z.number().int().nonnegative(),
  createdAt: z.iso.datetime(),
  updatedAt: z.iso.datetime(),
});

export type Source = z.infer<typeof sourceSchema>;

export const sourceListSchema = z.object({
  items: z.array(sourceSchema),
  total: z.number().int().nonnegative(),
});

export const sourceScanRequestSchema = z.object({
  ownershipAcknowledged: z.literal(true),
});

export const sourceScanResponseSchema = z.object({
  scanned: z.number().int().nonnegative(),
  registered: z.number().int().nonnegative(),
  existing: z.number().int().nonnegative(),
  skipped: z.number().int().nonnegative(),
  errors: z.array(z.string()),
  removed: z.number().int().nonnegative().default(0),
});

export type SourceScanResponse = z.infer<typeof sourceScanResponseSchema>;

export const youtubeConnectionSchema = z.object({
  configured: z.boolean(),
  connected: z.boolean(),
  channelId: z.string().nullable(),
  channelTitle: z.string().nullable(),
  scopes: z.array(z.string()),
  analyticsReady: z.boolean(),
  connectedAt: z.iso.datetime().nullable(),
});

export type YouTubeConnection = z.infer<typeof youtubeConnectionSchema>;

export const youtubeOAuthStartSchema = z.object({
  authorizationUrl: z.url(),
});

export const analyticsSyncRequestSchema = z.object({}).strict();

export const analyticsSyncResponseSchema = z.object({
  publishedClips: z.number().int().nonnegative(),
  synchronizedClips: z.number().int().nonnegative(),
  retrievedAt: z.iso.datetime(),
});

export type AnalyticsSyncResponse = z.infer<typeof analyticsSyncResponseSchema>;

export const artifactCleanupRequestSchema = z.object({
  confirmDeletion: z.boolean().default(false),
  previewToken: z.string().min(1).nullable().default(null),
});

export const artifactCleanupResponseSchema = z.object({
  deletionEnabled: z.boolean(),
  dryRun: z.boolean(),
  retentionDays: z.number().int().positive(),
  candidateRecords: z.number().int().nonnegative(),
  candidateFiles: z.number().int().nonnegative(),
  candidateBytes: z.number().int().nonnegative(),
  deletedFiles: z.number().int().nonnegative(),
  prunedRecords: z.number().int().nonnegative(),
  missingFiles: z.number().int().nonnegative(),
  errors: z.array(z.string()),
  previewToken: z.string().min(1).nullable(),
});

export type ArtifactCleanupResponse = z.infer<
  typeof artifactCleanupResponseSchema
>;

export const publicationMetadataSchema = z
  .object({
    title: z.string().trim().min(1).max(100),
    description: z.string().trim().max(5_000),
    tags: z.array(z.string().trim().min(1).max(100)).max(50),
    categoryId: z.string().regex(/^\d+$/),
    madeForKids: z.boolean(),
    containsSyntheticMedia: z.boolean(),
  })
  .superRefine((value, context) => {
    if (/[<>]/u.test(value.title)) {
      context.addIssue({
        code: "custom",
        message: "YouTube titles cannot contain angle brackets",
        path: ["title"],
      });
    }
    if (/[<>]/u.test(value.description)) {
      context.addIssue({
        code: "custom",
        message: "YouTube descriptions cannot contain angle brackets",
        path: ["description"],
      });
    }
    if (new TextEncoder().encode(value.description).length > 5_000) {
      context.addIssue({
        code: "custom",
        message: "YouTube descriptions cannot exceed 5,000 UTF-8 bytes",
        path: ["description"],
      });
    }
    const tagCharacters = value.tags.reduce(
      (total, tag, index) =>
        total +
        Array.from(tag).length +
        (tag.includes(" ") ? 2 : 0) +
        (index ? 1 : 0),
      0,
    );
    if (tagCharacters > 500) {
      context.addIssue({
        code: "custom",
        message: "YouTube tags cannot exceed 500 characters",
        path: ["tags"],
      });
    }
  });

export type PublicationMetadata = z.infer<typeof publicationMetadataSchema>;

export const candidateReviewActionSchema = z.discriminatedUnion("action", [
  z.object({
    action: z.literal("save_metadata"),
    expectedMetadataRevision: z.number().int().positive(),
    metadata: publicationMetadataSchema,
  }),
  z.object({
    action: z.literal("approve"),
    expectedReviewRevision: z.number().int().positive(),
    expectedMetadataRevision: z.number().int().positive(),
    previewArtifactId: z.string().uuid(),
    previewChecksum: z.string().regex(/^[0-9a-f]{64}$/),
    metadata: publicationMetadataSchema,
  }),
  z.object({
    action: z.literal("reject"),
    expectedReviewRevision: z.number().int().positive(),
  }),
]);

export type CandidateReviewAction = z.infer<typeof candidateReviewActionSchema>;

export const rejectRemainingRequestSchema = z.object({
  expectedRunStateRevision: z.number().int().positive(),
});

export const processingConfigurationSchema = z
  .object({
    transcription: z.object({
      provider: z.enum(["faster-whisper", "openai"]).default("faster-whisper"),
      model: z.string().trim().min(1).max(100),
      localModel: z.string().trim().min(1).max(100).nullable().optional(),
      language: z.string().trim().max(20).nullable(),
      device: z.enum(["auto", "cpu", "cuda"]),
      computeType: z.string().trim().min(1).max(50),
      beamSize: z.number().int().min(1).max(20),
      audioStreamIndex: z.number().int().nonnegative().optional(),
    }),
    selection: z.object({
      provider: z.literal("openai"),
      model: z.string().trim().min(1).max(100),
      promptRevision: z.string().trim().min(1).max(100),
      chunkSizeWords: z.number().int().min(200).max(10_000),
      chunkOverlapWords: z.number().int().min(0).max(9_999),
      minDurationMs: z.number().int().min(1_000).max(600_000),
      maxDurationMs: z.number().int().min(1_001).max(600_000),
      silenceGapMs: z.number().int().min(0).max(10_000),
      boundaryWindowWords: z.number().int().min(0).max(100),
      overlapThreshold: z.number().min(0.5).max(1),
      warningThreshold: z.number().int().min(1).max(100_000),
      hardCeiling: z.number().int().min(1).max(100_000),
    }),
    rendering: z.object({
      framingMode: z.enum(["center_crop", "single_face_tracking", "fit_blur"]),
      centerCropScale: z.number().min(0.5).max(1).default(0.75),
      trailingFootageMs: z.number().int().min(0).max(3_000).default(1_500),
      sceneFlipProbability: z.number().int().min(0).max(100).default(0),
      audioPitchSemitones: z.number().min(-3).max(3).multipleOf(0.5).default(0),
      overlayColor: z
        .string()
        .regex(/^#[0-9a-fA-F]{6}$/)
        .transform((value) => value.toUpperCase())
        .default("#000000"),
      overlayOpacity: z.number().int().min(0).max(50).default(0),
      colorFilter: z
        .enum(["none", "warm", "cool", "vivid", "monochrome"])
        .default("none"),
      colorFilterStrength: z.number().int().min(0).max(100).default(100),
      titleBannerEnabled: z.boolean().default(false),
      cherbiWatermarkEnabled: z.boolean().default(false),
      sceneThreshold: z.number().min(0.01).max(1),
      faceSampleIntervalMs: z.number().int().min(100).max(5_000),
      captionPreset: z.literal("clean-lower-third-v1"),
    }),
  })
  .superRefine((value, context) => {
    if (
      value.transcription.provider === "openai" &&
      value.transcription.model !== "whisper-1"
    ) {
      context.addIssue({
        code: "custom",
        message: "OpenAI transcription requires the whisper-1 model",
        path: ["transcription", "model"],
      });
    }
    if (value.selection.chunkOverlapWords >= value.selection.chunkSizeWords) {
      context.addIssue({
        code: "custom",
        message: "Chunk overlap must be smaller than chunk size",
        path: ["selection", "chunkOverlapWords"],
      });
    }
    if (value.selection.maxDurationMs <= value.selection.minDurationMs) {
      context.addIssue({
        code: "custom",
        message: "Maximum clip duration must exceed the minimum",
        path: ["selection", "maxDurationMs"],
      });
    }
    if (value.selection.hardCeiling < value.selection.warningThreshold) {
      context.addIssue({
        code: "custom",
        message: "Hard ceiling must be at least the warning threshold",
        path: ["selection", "hardCeiling"],
      });
    }
  });

export type ProcessingConfiguration = z.infer<
  typeof processingConfigurationSchema
>;

export const sampleRequestSchema = z
  .object({
    sourceId: z.string().uuid(),
    mode: z.enum(["existing", "auto"]),
    candidateId: z.string().uuid().nullable().optional(),
    goal: z.enum(["best_overall", "most_action"]).default("best_overall"),
    quality: z.enum(["preview", "final"]).default("preview"),
    configuration: processingConfigurationSchema,
    excludeSampleId: z.string().uuid().nullable().optional(),
  })
  .strict()
  .superRefine((value, context) => {
    if (value.mode === "existing" && !value.candidateId) {
      context.addIssue({
        code: "custom",
        message: "Choose an existing clip",
        path: ["candidateId"],
      });
    }
    if (value.mode === "auto" && value.candidateId) {
      context.addIssue({
        code: "custom",
        message: "Auto cannot use an existing clip ID",
        path: ["candidateId"],
      });
    }
    if (value.mode === "existing" && value.excludeSampleId) {
      context.addIssue({
        code: "custom",
        message: "Pick another scene is available in Auto mode",
        path: ["excludeSampleId"],
      });
    }
  });
export type SampleRequest = z.infer<typeof sampleRequestSchema>;

export const sampleSchema = z.object({
  id: z.string().uuid(),
  sourceId: z.string().uuid(),
  mode: z.enum(["existing", "auto"]),
  goal: z.enum(["best_overall", "most_action"]),
  quality: z.enum(["preview", "final"]),
  status: z.enum(["queued", "running", "completed", "failed"]),
  stage: z.string(),
  createdAt: z.string(),
  error: z.string().nullable(),
  title: z.string().nullable(),
  reason: z.string().nullable(),
  startMs: z.number().int().nonnegative().nullable(),
  endMs: z.number().int().positive().nullable(),
  videoAvailable: z.boolean(),
});
export type Sample = z.infer<typeof sampleSchema>;
export const sampleListSchema = z.object({ items: z.array(sampleSchema) });
export const sampleClipSchema = z.object({
  id: z.string().uuid(),
  startMs: z.number().int(),
  endMs: z.number().int(),
  title: z.string(),
  transcriptExcerpt: z.string(),
});
export type SampleClip = z.infer<typeof sampleClipSchema>;
export const sampleClipListSchema = z.object({
  items: z.array(sampleClipSchema),
  total: z.number().int().nonnegative(),
});

export const processingConfigurationUpdateSchema = z.object({
  expectedRevision: z.number().int().nonnegative(),
  configuration: processingConfigurationSchema,
});
export const sourceResetResponseSchema = z.object({
  sourceId: z.string().uuid(),
  deletedRuns: z.number().int().nonnegative(),
  deletedClips: z.number().int().nonnegative(),
  warning: z.string().nullable(),
});
export type SourceResetResponse = z.infer<typeof sourceResetResponseSchema>;

// Viewing observations are independent of upload progress and never establish strike status.
export const viewingAvailabilitySchema = z.object({
  status: z.enum([
    "checking",
    "no_restriction_reported",
    "restricted",
    "blocked_worldwide",
    "unavailable",
    "private",
    "processing",
    "unknown",
  ]),
  reason: z.string(),
  checkedAt: z.iso.datetime(),
  lastSuccessfulCheckAt: z.iso.datetime().nullable(),
  allowedCountries: z.array(z.string().regex(/^[A-Z]{2}$/)).nullable(),
  blockedCountries: z.array(z.string().regex(/^[A-Z]{2}$/)).nullable(),
  evidence: z.record(z.string(), z.unknown()),
  error: z.string().nullable(),
  failureCount: z.number().int().nonnegative(),
  claimStatus: z.literal("unknown"),
  strikeStatus: z.literal("unknown"),
});
export type ViewingAvailability = z.infer<typeof viewingAvailabilitySchema>;
