import {
  processingConfigurationSchema,
  type ProcessingConfiguration,
} from "@greenlight/contracts";

export function mergeProcessingConfiguration(
  defaults: ProcessingConfiguration,
  snapshot: Record<string, unknown>,
): ProcessingConfiguration {
  return processingConfigurationSchema.parse({
    transcription: {
      ...defaults.transcription,
      ...(isRecord(snapshot.transcription) ? snapshot.transcription : {}),
    },
    selection: {
      ...defaults.selection,
      ...(isRecord(snapshot.selection) ? snapshot.selection : {}),
    },
    rendering: {
      ...defaults.rendering,
      ...(isRecord(snapshot.rendering) ? snapshot.rendering : {}),
    },
  });
}

export function localTranscriptionModel(
  configuration: ProcessingConfiguration,
  defaultLocalModel: string,
): string {
  const transcription = configuration.transcription;
  return transcription.provider === "faster-whisper"
    ? transcription.model
    : (transcription.localModel ?? defaultLocalModel);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
