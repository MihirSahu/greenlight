import { describe, expect, it } from "vitest";

import {
  analyticsSyncRequestSchema,
  analyticsSyncResponseSchema,
  artifactCleanupRequestSchema,
  artifactCleanupResponseSchema,
  candidateReviewActionSchema,
  createWorkflowRunRequestSchema,
  healthSchema,
  processingConfigurationSchema,
  publicationMetadataSchema,
  publicationActionSchema,
  sourceListSchema,
  sourceScanRequestSchema,
  sourceSchema,
  workflowActionRequestSchema,
  workflowControlSchema,
  workflowRunListSchema,
  workflowRunSchema,
  youtubeConnectionSchema,
  youtubeOAuthStartSchema,
} from "../src/index";

describe("workflow contracts", () => {
  it("accepts the workflow health payload", () => {
    expect(
      healthSchema.parse({
        service: "workflow",
        status: "ok",
        version: "0.1.0",
        database: "ok",
        executor: {
          enabled: true,
          running: true,
          activeRunId: null,
          lockHeld: false,
          globalPaused: false,
        },
      }),
    ).toBeTruthy();
  });

  it("accepts nullable fields from the liveness response", () => {
    expect(
      healthSchema.parse({
        service: "workflow",
        status: "ok",
        version: "0.1.0",
        database: null,
        executor: null,
        detail: null,
      }),
    ).toBeTruthy();
  });

  it("validates YouTube connection and OAuth redirect responses", () => {
    expect(
      youtubeConnectionSchema.parse({
        configured: true,
        connected: true,
        channelId: "channel-1",
        channelTitle: "Greenlight",
        scopes: ["https://www.googleapis.com/auth/youtube"],
        analyticsReady: false,
        connectedAt: "2026-08-30T12:00:00.000Z",
      }),
    ).toBeTruthy();
    expect(
      youtubeOAuthStartSchema.parse({
        authorizationUrl:
          "https://accounts.google.com/o/oauth2/v2/auth?state=abc",
      }),
    ).toBeTruthy();
  });

  it("validates explicit analytics synchronization", () => {
    expect(analyticsSyncRequestSchema.parse({})).toEqual({});
    expect(
      analyticsSyncResponseSchema.parse({
        publishedClips: 3,
        synchronizedClips: 3,
        retrievedAt: "2026-08-31T12:00:00.000Z",
      }),
    ).toBeTruthy();
    expect(() =>
      analyticsSyncRequestSchema.parse({ unexpected: true }),
    ).toThrow();
  });

  it("accepts the explicit review completion action", () => {
    expect(
      workflowActionRequestSchema.parse({ action: "complete_review" }),
    ).toEqual({ action: "complete_review" });
  });

  it("validates global workflow controls and publication resolution", () => {
    expect(
      workflowControlSchema.parse({
        processingPaused: true,
        pausedAt: "2026-08-30T12:00:00.000Z",
        updatedAt: "2026-08-30T12:00:00.000Z",
      }),
    ).toBeTruthy();
    expect(publicationActionSchema.parse({ action: "skip" })).toBeTruthy();
  });

  it("requires authoritative totals on paginated collections", () => {
    expect(sourceListSchema.parse({ items: [], total: 12 })).toEqual({
      items: [],
      total: 12,
    });
    expect(workflowRunListSchema.parse({ items: [], total: 34 })).toEqual({
      items: [],
      total: 34,
    });
    expect(() => sourceListSchema.parse({ items: [] })).toThrow();
  });

  it("requires an explicit immutable configuration revision", () => {
    expect(createWorkflowRunRequestSchema.parse({ configRevision: 3 })).toEqual(
      { configRevision: 3 },
    );
    expect(() => createWorkflowRunRequestSchema.parse({})).toThrow();
  });

  it("validates candidate-volume confirmation and its optional raised ceiling", () => {
    expect(
      workflowActionRequestSchema.parse({
        action: "confirm_candidate_volume",
        candidateHardCeiling: 250,
      }),
    ).toEqual({
      action: "confirm_candidate_volume",
      candidateHardCeiling: 250,
    });
    expect(() =>
      workflowActionRequestSchema.parse({
        action: "confirm_candidate_volume",
        candidateHardCeiling: 0,
      }),
    ).toThrow();
  });

  it("rejects workflow runs without an immutable graph version", () => {
    expect(() =>
      workflowRunSchema.parse({
        id: "3d957824-98a8-495f-8a4f-399e9d847973",
        sourceId: "fd27cd37-5caf-4b54-8091-2cd2672c6d32",
        threadId: "run-1",
        graphVersion: "",
        configRevision: 1,
        status: "runnable",
        currentNode: null,
        attemptCount: 0,
        requestedAt: "2026-08-25T12:00:00.000Z",
        readyAt: "2026-08-25T12:00:00.000Z",
        startedAt: null,
        finishedAt: null,
        error: null,
        requiredAction: null,
      }),
    ).toThrow();
  });

  it("validates discovered sources and explicit ownership acknowledgement", () => {
    expect(
      sourceSchema.parse({
        id: "3d957824-98a8-495f-8a4f-399e9d847973",
        contentHash: "a".repeat(64),
        originalPath: "talk.mp4",
        fileSizeBytes: "1234",
        modifiedAt: "2026-08-25T12:00:00.000Z",
        technicalMetadata: {},
        status: "registered",
        activeRunStatus: null,
        ownershipAcknowledgedAt: "2026-08-25T12:00:00.000Z",
        workflowRunCount: 0,
        createdAt: "2026-08-25T12:00:00.000Z",
        updatedAt: "2026-08-25T12:00:00.000Z",
      }),
    ).toBeTruthy();
    expect(() =>
      sourceScanRequestSchema.parse({ ownershipAcknowledged: false }),
    ).toThrow();
  });

  it("validates publication metadata and binds approval to an exact preview", () => {
    const metadata = publicationMetadataSchema.parse({
      title: "A useful clip",
      description: "The publication description",
      tags: ["topic"],
      categoryId: "22",
      madeForKids: false,
      containsSyntheticMedia: false,
    });

    expect(
      candidateReviewActionSchema.parse({
        action: "approve",
        expectedReviewRevision: 1,
        expectedMetadataRevision: 1,
        previewArtifactId: "3d957824-98a8-495f-8a4f-399e9d847973",
        previewChecksum: "a".repeat(64),
        metadata,
      }),
    ).toMatchObject({ action: "approve", metadata });
    expect(() =>
      candidateReviewActionSchema.parse({
        action: "approve",
        expectedReviewRevision: 1,
        expectedMetadataRevision: 1,
        previewArtifactId: "3d957824-98a8-495f-8a4f-399e9d847973",
        previewChecksum: "not-a-checksum",
        metadata,
      }),
    ).toThrow();
    expect(() =>
      publicationMetadataSchema.parse({
        ...metadata,
        description: "é".repeat(3_000),
      }),
    ).toThrow(/5,000 UTF-8 bytes/);
    expect(() =>
      publicationMetadataSchema.parse({
        ...metadata,
        tags: Array.from({ length: 6 }, () => "tag with many spaces".repeat(5)),
      }),
    ).toThrow(/500 characters/);
  });

  it("validates framing and trailing footage independently", () => {
    const rendering = processingConfigurationSchema.shape.rendering;
    const base = {
      framingMode: "fit_blur",
      sceneThreshold: 0.3,
      faceSampleIntervalMs: 500,
      captionPreset: "clean-lower-third-v1",
    };
    expect(rendering.parse(base).trailingFootageMs).toBe(1_500);
    expect(rendering.parse(base).centerCropScale).toBe(0.75);
    expect(rendering.parse(base).sceneFlipProbability).toBe(0);
    expect(rendering.parse(base).audioPitchSemitones).toBe(0);
    expect(rendering.parse(base)).toMatchObject({
      titleBannerEnabled: false,
      cherbiWatermarkEnabled: false,
      overlayColor: "#000000",
      overlayOpacity: 0,
      colorFilter: "none",
      colorFilterStrength: 100,
    });
    expect(
      rendering.parse({
        ...base,
        overlayColor: "#abcdef",
        overlayOpacity: 50,
        colorFilter: "warm",
        colorFilterStrength: 0,
      }),
    ).toMatchObject({
      overlayColor: "#ABCDEF",
      overlayOpacity: 50,
      colorFilter: "warm",
      colorFilterStrength: 0,
    });
    for (const visual of [
      { titleBannerEnabled: "true" },
      { cherbiWatermarkEnabled: 1 },
      { overlayColor: "red" },
      { overlayColor: "#fff" },
      { overlayColor: "#ffffff,negate" },
      { overlayOpacity: 51 },
      { overlayOpacity: -1 },
      { overlayOpacity: 0.5 },
      { colorFilter: "unknown" },
      { colorFilterStrength: -1 },
      { colorFilterStrength: 101 },
    ])
      expect(() => rendering.parse({ ...base, ...visual })).toThrow();
    for (const sceneFlipProbability of [0, 1, 50, 100]) {
      expect(
        rendering.parse({ ...base, sceneFlipProbability }).sceneFlipProbability,
      ).toBe(sceneFlipProbability);
    }
    for (const audioPitchSemitones of [-3, -0.5, 0, 2.5, 3]) {
      expect(
        rendering.parse({ ...base, audioPitchSemitones }).audioPitchSemitones,
      ).toBe(audioPitchSemitones);
    }
    for (const sceneFlipProbability of [-1, 101, 0.5, NaN]) {
      expect(() =>
        rendering.parse({ ...base, sceneFlipProbability }),
      ).toThrow();
    }
    for (const audioPitchSemitones of [-3.5, 3.5, 0.1, NaN, Infinity]) {
      expect(() => rendering.parse({ ...base, audioPitchSemitones })).toThrow();
    }
    for (const centerCropScale of [0.5, 0.63, 0.75, 1]) {
      expect(
        rendering.parse({ ...base, centerCropScale }).centerCropScale,
      ).toBe(centerCropScale);
    }
    for (const centerCropScale of [0, 0.49, 1.01, NaN, Infinity]) {
      expect(() => rendering.parse({ ...base, centerCropScale })).toThrow();
    }
    for (const trailingFootageMs of [0, 1_200, 3_000]) {
      expect(
        rendering.parse({ ...base, trailingFootageMs }).trailingFootageMs,
      ).toBe(trailingFootageMs);
    }
    for (const trailingFootageMs of [-1, 3_001, 1.5]) {
      expect(() => rendering.parse({ ...base, trailingFootageMs })).toThrow();
    }
    expect(
      rendering.parse({ ...base, framingMode: "center_crop" }).framingMode,
    ).toBe("center_crop");
  });

  it("enforces processing configuration relationships", () => {
    const configuration = {
      transcription: {
        model: "large-v3",
        language: null,
        device: "auto" as const,
        computeType: "default",
        beamSize: 5,
        audioStreamIndex: 2,
      },
      selection: {
        provider: "openai" as const,
        model: "gpt-5.6-luna",
        promptRevision: "clip-selection-v1",
        chunkSizeWords: 1_200,
        chunkOverlapWords: 200,
        minDurationMs: 15_000,
        maxDurationMs: 180_000,
        silenceGapMs: 700,
        boundaryWindowWords: 12,
        overlapThreshold: 0.85,
        warningThreshold: 50,
        hardCeiling: 200,
      },
      rendering: {
        framingMode: "center_crop" as const,
        sceneThreshold: 0.3,
        faceSampleIntervalMs: 500,
        captionPreset: "clean-lower-third-v1" as const,
      },
    };

    const local = processingConfigurationSchema.parse(configuration);
    expect(local.transcription.provider).toBe("faster-whisper");
    expect(local.transcription.audioStreamIndex).toBe(2);
    expect(
      processingConfigurationSchema.parse({
        ...configuration,
        transcription: {
          ...configuration.transcription,
          provider: "openai",
          model: "whisper-1",
          localModel: "turbo",
        },
      }).transcription,
    ).toMatchObject({
      provider: "openai",
      model: "whisper-1",
      localModel: "turbo",
    });
    expect(() =>
      processingConfigurationSchema.parse({
        ...configuration,
        transcription: { ...configuration.transcription, provider: "openai" },
      }),
    ).toThrow(/whisper-1/);
    expect(() =>
      processingConfigurationSchema.parse({
        ...configuration,
        transcription: { ...configuration.transcription, provider: "unknown" },
      }),
    ).toThrow();
    expect(() =>
      processingConfigurationSchema.parse({
        ...configuration,
        selection: {
          ...configuration.selection,
          warningThreshold: 201,
          hardCeiling: 200,
        },
      }),
    ).toThrow(/Hard ceiling/);
  });

  it("keeps artifact cleanup explicit and measurable", () => {
    expect(artifactCleanupRequestSchema.parse({})).toEqual({
      confirmDeletion: false,
      previewToken: null,
    });
    expect(
      artifactCleanupResponseSchema.parse({
        deletionEnabled: false,
        dryRun: true,
        retentionDays: 30,
        candidateRecords: 3,
        candidateFiles: 2,
        candidateBytes: 4_096,
        deletedFiles: 0,
        prunedRecords: 0,
        missingFiles: 0,
        errors: [],
        previewToken: "signed-preview",
      }),
    ).toMatchObject({
      dryRun: true,
      candidateFiles: 2,
      previewToken: "signed-preview",
    });
  });
});
