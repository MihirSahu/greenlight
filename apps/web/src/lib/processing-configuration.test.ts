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
    centerCropScale: 0.75,
    trailingFootageMs: 1_500,
    sceneFlipProbability: 0,
    audioPitchSemitones: 0,
    overlayColor: "#000000",
    overlayOpacity: 0,
    colorFilter: "none",
    colorFilterStrength: 100,
    titleBannerEnabled: false,
    cherbiWatermarkEnabled: false,
    sceneThreshold: 0.25,
    faceSampleIntervalMs: 400,
    captionPreset: "clean-lower-third-v1",
  },
};

describe("processing configuration merging", () => {
  it("round-trips branding toggles and defaults old settings to off", () => {
    const selected = mergeProcessingConfiguration(serviceDefaults, {
      rendering: { titleBannerEnabled: true, cherbiWatermarkEnabled: true },
    });
    expect(
      mergeProcessingConfiguration(
        serviceDefaults,
        JSON.parse(JSON.stringify(selected)),
      ),
    ).toEqual(selected);
    expect(
      mergeProcessingConfiguration(serviceDefaults, {}).rendering,
    ).toMatchObject({
      titleBannerEnabled: false,
      cherbiWatermarkEnabled: false,
    });
  });
  it("round-trips overlays and color filters, with disabled legacy defaults", () => {
    const visual = {
      overlayColor: "#aabbcc",
      overlayOpacity: 20,
      colorFilter: "cool",
      colorFilterStrength: 65,
    };
    const selected = mergeProcessingConfiguration(serviceDefaults, {
      rendering: visual,
    });
    expect(selected.rendering).toMatchObject({
      ...visual,
      overlayColor: "#AABBCC",
    });
    expect(
      mergeProcessingConfiguration(
        serviceDefaults,
        JSON.parse(JSON.stringify(selected)),
      ),
    ).toEqual(selected);
    expect(
      mergeProcessingConfiguration(serviceDefaults, {}).rendering,
    ).toMatchObject({ overlayOpacity: 0, colorFilter: "none" });
  });
  it("round-trips scene flip and whole-audio pitch settings", () => {
    const selected = mergeProcessingConfiguration(serviceDefaults, {
      rendering: { sceneFlipProbability: 42, audioPitchSemitones: -1.5 },
    });
    expect(
      mergeProcessingConfiguration(
        serviceDefaults,
        JSON.parse(JSON.stringify(selected)),
      ),
    ).toEqual(selected);
    expect(selected.rendering.sceneFlipProbability).toBe(42);
    expect(selected.rendering.audioPitchSemitones).toBe(-1.5);
    expect(
      mergeProcessingConfiguration(serviceDefaults, {}).rendering
        .sceneFlipProbability,
    ).toBe(0);
  });
  it("preserves zoom through saving and changing framing modes", () => {
    const selected = mergeProcessingConfiguration(serviceDefaults, {
      rendering: { framingMode: "center_crop", centerCropScale: 0.63 },
    });
    const full = mergeProcessingConfiguration(serviceDefaults, {
      ...selected,
      rendering: { ...selected.rendering, framingMode: "fit_blur" },
    });
    const restored = mergeProcessingConfiguration(serviceDefaults, {
      ...JSON.parse(JSON.stringify(full)),
      rendering: { ...full.rendering, framingMode: "center_crop" },
    });
    expect(restored.rendering.centerCropScale).toBe(0.63);
    expect(
      mergeProcessingConfiguration(serviceDefaults, {}).rendering
        .centerCropScale,
    ).toBe(0.75);
  });
  it("round-trips full-frame and trailing settings without rewriting explicit legacy framing", () => {
    const selected = mergeProcessingConfiguration(serviceDefaults, {
      rendering: { framingMode: "fit_blur", trailingFootageMs: 1_200 },
    });
    expect(
      mergeProcessingConfiguration(
        serviceDefaults,
        JSON.parse(JSON.stringify(selected)),
      ),
    ).toEqual(selected);
    const legacy = mergeProcessingConfiguration(serviceDefaults, {
      rendering: { framingMode: "center_crop" },
    });
    expect(legacy.rendering.framingMode).toBe("center_crop");
    expect(legacy.rendering.trailingFootageMs).toBe(1_500);
    const zero = mergeProcessingConfiguration(serviceDefaults, {
      rendering: { trailingFootageMs: 0 },
    });
    expect(zero.rendering.trailingFootageMs).toBe(0);
  });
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
