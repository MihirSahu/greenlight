import { describe, expect, it } from "vitest";

import type { ProcessingConfiguration } from "@greenlight/contracts";

import {
  localTranscriptionModel,
  mergeProcessingConfiguration,
} from "./processing-configuration";

const serviceDefaults: ProcessingConfiguration = {
  transcription: {
    provider: "faster-whisper",
    model: "turbo",
    language: "en",
    device: "cuda",
    computeType: "float16",
    beamSize: 3,
  },
  selection: {
    provider: "openai",
    model: "configured-model",
    promptRevision: "configured-prompt",
    chunkSizeWords: 900,
    chunkOverlapWords: 100,
    minDurationMs: 20_000,
    maxDurationMs: 60_000,
    silenceGapMs: 500,
    boundaryWindowWords: 10,
    overlapThreshold: 0.8,
    warningThreshold: 25,
    hardCeiling: 100,
  },
  rendering: {
    framingMode: "single_face_tracking",
    sceneThreshold: 0.25,
    faceSampleIntervalMs: 400,
    captionPreset: "clean-lower-third-v1",
  },
};

describe("processing configuration merging", () => {
  it("preserves workflow-service defaults when a snapshot omits fields", () => {
    const configuration = mergeProcessingConfiguration(serviceDefaults, {
      selection: { hardCeiling: 150 },
    });

    expect(configuration.transcription.model).toBe("turbo");
    expect(configuration.rendering.framingMode).toBe("single_face_tracking");
    expect(configuration.selection.model).toBe("configured-model");
    expect(configuration.selection.hardCeiling).toBe(150);
  });

  it("preserves the configured audio stream across settings edits", () => {
    const configuration = mergeProcessingConfiguration(serviceDefaults, {
      transcription: { audioStreamIndex: 3 },
    });

    expect(configuration.transcription.audioStreamIndex).toBe(3);
  });

  it("loads older snapshots as local and honors the saved OpenAI provider", () => {
    const legacy = mergeProcessingConfiguration(serviceDefaults, {
      transcription: { model: "large-v3" },
    });
    expect(legacy.transcription.provider).toBe("faster-whisper");

    const remote = mergeProcessingConfiguration(serviceDefaults, {
      transcription: { provider: "openai", model: "whisper-1" },
    });
    expect(remote.transcription.provider).toBe("openai");
    expect(remote.transcription.model).toBe("whisper-1");
  });

  it("restores the prior local model after OpenAI and falls back for older snapshots", () => {
    const saved = mergeProcessingConfiguration(serviceDefaults, {
      transcription: {
        provider: "openai",
        model: "whisper-1",
        localModel: "small",
      },
    });
    expect(localTranscriptionModel(saved, "turbo")).toBe("small");

    const older = mergeProcessingConfiguration(serviceDefaults, {
      transcription: { provider: "openai", model: "whisper-1" },
    });
    expect(localTranscriptionModel(older, "turbo")).toBe("turbo");
    expect(localTranscriptionModel(serviceDefaults, "large-v3")).toBe("turbo");
  });
});
