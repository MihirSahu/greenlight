import { describe, expect, it } from "vitest";

import type { ProcessingConfiguration } from "@greenlight/contracts";

import { mergeProcessingConfiguration } from "./processing-configuration";

const serviceDefaults: ProcessingConfiguration = {
  transcription: {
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
});
