"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FlaskConical, Save } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import {
  processingConfigurationSchema,
  type ProcessingConfiguration,
} from "@greenlight/contracts";

import { SectionLabel } from "@/components/dashboard-primitives";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { localTranscriptionModel } from "@/lib/processing-configuration";

export function SettingsForm({
  defaultLocalModel,
  initialRevision,
  initialConfiguration,
  onGenerate,
  onConfigurationChange,
  controls,
  result,
  busy = false,
  existingClip = false,
  sampleQuality = "preview",
}: {
  defaultLocalModel: string;
  initialRevision: number;
  initialConfiguration: ProcessingConfiguration;
  onGenerate?: (configuration: ProcessingConfiguration) => Promise<void>;
  onConfigurationChange?: (configuration: ProcessingConfiguration) => void;
  controls?: React.ReactNode;
  result?: React.ReactNode;
  busy?: boolean;
  existingClip?: boolean;
  sampleQuality?: "preview" | "final";
}) {
  const client = useQueryClient();
  const router = useRouter();
  const [revision, setRevision] = useState(initialRevision);
  const [configuration, setConfiguration] = useState(initialConfiguration);
  const [localModel, setLocalModel] = useState(() =>
    localTranscriptionModel(initialConfiguration, defaultLocalModel),
  );
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    onConfigurationChange?.(configuration);
  }, [configuration, onConfigurationChange]);
  const mutation = useMutation({
    mutationFn: async () => {
      setSaved(false);
      const parsed = processingConfigurationSchema.safeParse(configuration);
      if (!parsed.success)
        throw new Error(
          parsed.error.issues[0]?.message ?? "Settings are invalid.",
        );
      if (onGenerate) {
        await onGenerate(parsed.data);
        return { revision, configuration: parsed.data };
      }
      const response = await fetch("/api/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          expectedRevision: revision,
          configuration: parsed.data,
        }),
      });
      const body = (await response.json().catch(() => null)) as {
        revision?: number;
        configuration?: ProcessingConfiguration;
        detail?: string;
      } | null;
      if (!response.ok || body?.revision === undefined)
        throw new Error(body?.detail ?? "Settings could not be saved.");
      return {
        revision: body.revision,
        configuration: body.configuration ?? parsed.data,
      };
    },
    onSuccess: async (result) => {
      if (onGenerate) return;
      setRevision(result.revision);
      setConfiguration(result.configuration);
      setSaved(true);
      await client.invalidateQueries({ queryKey: ["settings"] });
      router.refresh();
    },
  });

  const setTranscription = <
    K extends keyof ProcessingConfiguration["transcription"],
  >(
    key: K,
    value: ProcessingConfiguration["transcription"][K],
  ) =>
    setConfiguration((current) => ({
      ...current,
      transcription: { ...current.transcription, [key]: value },
    }));
  const setSelection = <K extends keyof ProcessingConfiguration["selection"]>(
    key: K,
    value: ProcessingConfiguration["selection"][K],
  ) =>
    setConfiguration((current) => ({
      ...current,
      selection: { ...current.selection, [key]: value },
    }));
  const setRendering = <K extends keyof ProcessingConfiguration["rendering"]>(
    key: K,
    value: ProcessingConfiguration["rendering"][K],
  ) =>
    setConfiguration((current) => ({
      ...current,
      rendering: { ...current.rendering, [key]: value },
    }));

  return (
    <form
      className="flex flex-col gap-7 px-5 pb-10 pt-7 md:px-12"
      onSubmit={(event) => {
        event.preventDefault();
        mutation.mutate();
      }}
    >
      {controls}
      {result}
      <fieldset className="contents" disabled={mutation.isPending || busy}>
        <div className="grid w-full min-w-0 gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
          <div className="flex min-w-0 flex-col gap-[18px]">
            {existingClip ? (
              <p className="text-sm text-[#9aa1ae]">
                Existing clips keep their original dialogue, audio track, and
                timing. Only rendering settings apply.
              </p>
            ) : null}
            <fieldset className="contents" disabled={existingClip}>
              <SettingsCard
                description="Speech recognition and timestamp generation."
                id="transcription"
                title="Transcription"
              >
                <Row
                  hint="Where speech recognition runs"
                  label="Transcription provider"
                >
                  <select
                    className={selectClass}
                    onChange={(event) => {
                      const provider = event.target.value as
                        "faster-whisper" | "openai";
                      setConfiguration((current) => ({
                        ...current,
                        transcription: {
                          ...current.transcription,
                          provider,
                          model:
                            provider === "openai" ? "whisper-1" : localModel,
                          localModel:
                            current.transcription.provider ===
                              "faster-whisper" &&
                            current.transcription.model.trim()
                              ? current.transcription.model
                              : localModel,
                        },
                      }));
                    }}
                    value={configuration.transcription.provider}
                  >
                    <option value="faster-whisper">
                      Local · faster-whisper
                    </option>
                    <option value="openai">OpenAI · Whisper API</option>
                  </select>
                </Row>
                {configuration.transcription.provider === "openai" ? (
                  <div className="border-b border-[#2b303b] px-[22px] py-4 text-sm text-[#aab1bf]">
                    Uses whisper-1 with word timestamps. Audio is sent to OpenAI
                    using the same API key as clip analysis. Transcription is
                    billed separately from clip analysis.
                  </div>
                ) : (
                  <Row
                    hint="Quality and compute tradeoff"
                    label="Local Whisper model"
                  >
                    <Input
                      onChange={(event) => {
                        const model = event.target.value;
                        if (model.trim()) setLocalModel(model);
                        setConfiguration((current) => ({
                          ...current,
                          transcription: {
                            ...current.transcription,
                            model,
                            localModel: model.trim()
                              ? model
                              : current.transcription.localModel,
                          },
                        }));
                      }}
                      value={configuration.transcription.model}
                    />
                  </Row>
                )}
                <Row
                  hint="Blank detects source speech automatically. Captions are translated to English."
                  label="Source language"
                >
                  <Input
                    onChange={(event) =>
                      setTranscription(
                        "language",
                        event.target.value.trim() || null,
                      )
                    }
                    placeholder="Auto-detect"
                    value={configuration.transcription.language ?? ""}
                  />
                </Row>
                {configuration.transcription.provider === "faster-whisper" ? (
                  <>
                    <Row hint="Auto, CPU, or CUDA" label="Compute device">
                      <select
                        className={selectClass}
                        onChange={(event) =>
                          setTranscription(
                            "device",
                            event.target.value as "auto" | "cpu" | "cuda",
                          )
                        }
                        value={configuration.transcription.device}
                      >
                        <option value="auto">Auto</option>
                        <option value="cpu">CPU</option>
                        <option value="cuda">CUDA</option>
                      </select>
                    </Row>
                    <Row hint="Inference precision" label="Compute type">
                      <Input
                        onChange={(event) =>
                          setTranscription("computeType", event.target.value)
                        }
                        value={configuration.transcription.computeType}
                      />
                    </Row>
                    <Row hint="Accuracy and latency tradeoff" label="Beam size">
                      <NumberInput
                        max={20}
                        min={1}
                        onChange={(value) =>
                          setTranscription("beamSize", value)
                        }
                        value={configuration.transcription.beamSize}
                      />
                    </Row>
                  </>
                ) : null}
              </SettingsCard>

              <SettingsCard
                description="Create many useful clips without flooding review."
                id="analysis-and-volume"
                title="Analysis & volume guard"
              >
                <Row
                  hint="OpenAI model used for span selection"
                  label="Analyzer model"
                >
                  <Input
                    onChange={(event) =>
                      setSelection("model", event.target.value)
                    }
                    value={configuration.selection.model}
                  />
                </Row>
                <Row hint="Selection prompt contract" label="Prompt revision">
                  <Input
                    onChange={(event) =>
                      setSelection("promptRevision", event.target.value)
                    }
                    value={configuration.selection.promptRevision}
                  />
                </Row>
                <div className="grid gap-px bg-[#2b303b] sm:grid-cols-2">
                  <CompactNumber
                    label="Warning threshold"
                    min={1}
                    onChange={(value) =>
                      setSelection("warningThreshold", value)
                    }
                    value={configuration.selection.warningThreshold}
                  />
                  <CompactNumber
                    label="Hard ceiling"
                    min={1}
                    onChange={(value) => setSelection("hardCeiling", value)}
                    value={configuration.selection.hardCeiling}
                  />
                  <CompactNumber
                    label="Minimum duration (ms)"
                    min={1_000}
                    onChange={(value) => setSelection("minDurationMs", value)}
                    step={1_000}
                    value={configuration.selection.minDurationMs}
                  />
                  <CompactNumber
                    label="Maximum duration (ms)"
                    min={1_001}
                    onChange={(value) => setSelection("maxDurationMs", value)}
                    step={1}
                    value={configuration.selection.maxDurationMs}
                  />
                </div>
                <details className="border-t border-[#2b303b] px-[22px] py-4 text-sm">
                  <summary className="cursor-pointer font-bold text-[#c4cad5]">
                    Advanced analysis settings
                  </summary>
                  <div className="mt-4 grid gap-4 sm:grid-cols-2">
                    <MiniNumber
                      label="Chunk words"
                      value={configuration.selection.chunkSizeWords}
                      onChange={(value) =>
                        setSelection("chunkSizeWords", value)
                      }
                    />
                    <MiniNumber
                      label="Overlap words"
                      value={configuration.selection.chunkOverlapWords}
                      onChange={(value) =>
                        setSelection("chunkOverlapWords", value)
                      }
                    />
                    <MiniNumber
                      label="Silence gap (ms)"
                      value={configuration.selection.silenceGapMs}
                      onChange={(value) => setSelection("silenceGapMs", value)}
                    />
                    <MiniNumber
                      label="Boundary words"
                      value={configuration.selection.boundaryWindowWords}
                      onChange={(value) =>
                        setSelection("boundaryWindowWords", value)
                      }
                    />
                    <MiniNumber
                      label="Overlap threshold"
                      value={configuration.selection.overlapThreshold}
                      step={0.01}
                      onChange={(value) =>
                        setSelection("overlapThreshold", value)
                      }
                    />
                  </div>
                </details>
              </SettingsCard>
            </fieldset>
          </div>

          <aside className="flex flex-col gap-[18px]">
            <div
              className="rounded-[7px] border border-[#2b303b] bg-[#141720] p-5"
              id="preview-and-captions"
            >
              <SectionLabel>Preview & captions</SectionLabel>
              <RowLite
                label="Canvas"
                value={
                  onGenerate && sampleQuality === "preview"
                    ? "360 × 640"
                    : "1080 × 1920"
                }
              />
              <RowLite
                label="Caption preset"
                value={configuration.rendering.captionPreset}
              />
              <fieldset className="mt-5">
                <legend className="text-xs text-[#9aa1ae]">
                  Video framing
                </legend>
                <div className="mt-2 space-y-2">
                  {[
                    {
                      value: "fit_blur",
                      label: "Full frame + blurred background",
                      description:
                        "Wider view: keeps the entire image and fills the vertical background with blur.",
                    },
                    {
                      value: "center_crop",
                      label: "Center crop",
                      description:
                        "Adjustable centered crop with a blurred background when zoomed out.",
                    },
                    {
                      value: "single_face_tracking",
                      label: "Single-face tracking",
                      description:
                        "Crops vertically and follows one face. Requires the face detector.",
                    },
                  ].map((mode) => (
                    <label
                      key={mode.value}
                      className={`flex cursor-pointer gap-3 rounded-md border p-3 ${configuration.rendering.framingMode === mode.value ? "border-[#5c7cff] bg-[#5c7cff]/10" : "border-[#2b303b]"}`}
                    >
                      <input
                        type="radio"
                        name="framingMode"
                        value={mode.value}
                        className="mt-1 accent-[#5c7cff]"
                        checked={
                          configuration.rendering.framingMode === mode.value
                        }
                        onChange={() =>
                          setRendering(
                            "framingMode",
                            mode.value as ProcessingConfiguration["rendering"]["framingMode"],
                          )
                        }
                      />
                      <span>
                        <span className="block text-sm text-[#f2f4f8]">
                          {mode.label}
                        </span>
                        <span className="mt-1 block text-xs leading-relaxed text-[#9aa1ae]">
                          {mode.description}
                        </span>
                      </span>
                    </label>
                  ))}
                </div>
                <p className="mt-2 text-xs text-[#9aa1ae]">
                  {onGenerate
                    ? "Applies to this sample only."
                    : "Save Settings before starting a new run. Existing previews keep their framing."}
                </p>
              </fieldset>
              {configuration.rendering.framingMode === "center_crop" && (
                <div className="mt-4">
                  <label
                    className="flex justify-between text-xs text-[#9aa1ae]"
                    htmlFor="center-crop-zoom"
                  >
                    <span>Zoom</span>
                    <span>
                      {Math.round(
                        configuration.rendering.centerCropScale * 100,
                      )}
                      %
                    </span>
                  </label>
                  <input
                    id="center-crop-zoom"
                    className="mt-3 w-full accent-[#5c7cff]"
                    type="range"
                    min={50}
                    max={100}
                    step={1}
                    value={Math.round(
                      configuration.rendering.centerCropScale * 100,
                    )}
                    aria-valuetext={`${Math.round(configuration.rendering.centerCropScale * 100)}% zoom`}
                    onChange={(event) =>
                      setRendering(
                        "centerCropScale",
                        Number(event.target.value) / 100,
                      )
                    }
                  />
                  <div className="flex justify-between text-xs text-[#9aa1ae]">
                    <span>50% · Wider</span>
                    <span>100% · Tight crop</span>
                  </div>
                  <p className="mt-2 text-xs leading-relaxed text-[#9aa1ae]">
                    Lower zoom shows more of the scene. 75% is the moderate
                    preset.{" "}
                    {onGenerate
                      ? "Applied when you generate a sample."
                      : "Save before starting a new run."}
                  </p>
                </div>
              )}
              <p className="mt-4 text-xs leading-relaxed text-[#9aa1ae]">
                {onGenerate ? "Samples" : "New runs"} use English subtitles and
                keep the selected source audio. Other languages are translated
                for captions; voices are not dubbed.
              </p>
              <fieldset className="mt-5 space-y-3 border-t border-[#303544] pt-5">
                <legend className="text-sm font-bold text-[#f2f4f8]">
                  Title and branding
                </legend>
                <label className="flex items-start gap-3 text-sm text-[#f2f4f8]">
                  <input
                    type="checkbox"
                    className="mt-1 accent-[#5c7cff]"
                    checked={configuration.rendering.titleBannerEnabled}
                    onChange={(event) =>
                      setRendering("titleBannerEnabled", event.target.checked)
                    }
                  />
                  <span>
                    Show title banner
                    <span className="mt-1 block text-xs leading-relaxed text-[#9aa1ae]">
                      White text with a red underline on a black header above
                      the footage. Long titles are shortened by AI and sized to
                      fit. The full publication title is kept.
                    </span>
                  </span>
                </label>
                <label className="flex items-start gap-3 text-sm text-[#f2f4f8]">
                  <input
                    type="checkbox"
                    className="mt-1 accent-[#5c7cff]"
                    checked={configuration.rendering.cherbiWatermarkEnabled}
                    onChange={(event) =>
                      setRendering(
                        "cherbiWatermarkEnabled",
                        event.target.checked,
                      )
                    }
                  />
                  <span>
                    Show Cherbi watermark
                    <span className="mt-1 block text-xs leading-relaxed text-[#9aa1ae]">
                      Outlined Cherbi lettering and a cherry icon in the lower
                      right, below the subtitles.
                    </span>
                  </span>
                </label>
                <p className="text-xs leading-relaxed text-[#9aa1ae]">
                  {onGenerate
                    ? "Branding is baked into this sample. Auto uses the selected scene title; Existing clip uses its saved title."
                    : "Save before starting a new run. Branding is baked into each preview and preserved in the final video. Later publication title edits do not change the banner."}
                </p>
              </fieldset>
              <div className="mt-4">
                <label
                  className="flex justify-between text-xs text-[#9aa1ae]"
                  htmlFor="scene-flip-probability"
                >
                  <span>Scene flip probability</span>
                  <span>{configuration.rendering.sceneFlipProbability}%</span>
                </label>
                <input
                  id="scene-flip-probability"
                  className="mt-3 w-full accent-[#5c7cff]"
                  type="range"
                  min={0}
                  max={100}
                  step={1}
                  value={configuration.rendering.sceneFlipProbability}
                  aria-valuetext={`${configuration.rendering.sceneFlipProbability}% chance per scene`}
                  onChange={(event) =>
                    setRendering(
                      "sceneFlipProbability",
                      Number(event.target.value),
                    )
                  }
                />
                <p className="mt-2 text-xs leading-relaxed text-[#9aa1ae]">
                  0% is off; 100% flips every scene. Each detected scene gets
                  one random choice per run, shared by overlapping clips and
                  final renders. Generated subtitles stay readable. Scene
                  analysis runs when processing begins, reusing cached cuts.
                </p>
              </div>
              <div className="mt-4">
                <label
                  className="flex justify-between text-xs text-[#9aa1ae]"
                  htmlFor="audio-pitch"
                >
                  <span>Audio pitch</span>
                  <span>
                    {configuration.rendering.audioPitchSemitones > 0 ? "+" : ""}
                    {configuration.rendering.audioPitchSemitones} semitones
                  </span>
                </label>
                <input
                  id="audio-pitch"
                  className="mt-3 w-full accent-[#5c7cff]"
                  type="range"
                  min={-3}
                  max={3}
                  step={0.5}
                  value={configuration.rendering.audioPitchSemitones}
                  aria-valuetext={`${configuration.rendering.audioPitchSemitones} semitones`}
                  onChange={(event) =>
                    setRendering(
                      "audioPitchSemitones",
                      Number(event.target.value),
                    )
                  }
                />
                <p className="mt-2 text-xs leading-relaxed text-[#9aa1ae]">
                  Applies to all source audio, including music and effects,
                  while keeping playback speed and timing. 0 is off.{" "}
                  {onGenerate
                    ? "Applies to this sample only."
                    : "Save these settings before starting a new run; existing previews stay unchanged."}
                </p>
              </div>
              <div className="mt-4 space-y-3">
                <label
                  className="flex items-center justify-between text-xs text-[#9aa1ae]"
                  htmlFor="overlay-color"
                >
                  <span>Transparent color overlay</span>
                  <input
                    id="overlay-color"
                    className="h-8 w-12 cursor-pointer rounded border border-[#2b303b] bg-transparent"
                    type="color"
                    value={configuration.rendering.overlayColor}
                    onChange={(event) =>
                      setRendering("overlayColor", event.target.value)
                    }
                  />
                </label>
                <label
                  className="flex justify-between text-xs text-[#9aa1ae]"
                  htmlFor="overlay-opacity"
                >
                  <span>Overlay opacity</span>
                  <span>{configuration.rendering.overlayOpacity}%</span>
                </label>
                <input
                  id="overlay-opacity"
                  className="w-full accent-[#5c7cff]"
                  type="range"
                  min={0}
                  max={50}
                  step={1}
                  value={configuration.rendering.overlayOpacity}
                  aria-valuetext={`${configuration.rendering.overlayOpacity}% opacity`}
                  onChange={(event) =>
                    setRendering("overlayOpacity", Number(event.target.value))
                  }
                />
                <p className="text-xs leading-relaxed text-[#9aa1ae]">
                  Tints the entire video with the selected color. 0% is off; 50%
                  blends equal parts color and footage. Subtitles keep their
                  original appearance.
                </p>
              </div>
              <div className="mt-4 space-y-3">
                <label
                  className="block text-xs text-[#9aa1ae]"
                  htmlFor="color-filter"
                >
                  Color filter
                </label>
                <select
                  id="color-filter"
                  className="w-full rounded border border-[#2b303b] bg-[#10131a] p-2 text-sm text-white"
                  value={configuration.rendering.colorFilter}
                  onChange={(event) =>
                    setRendering(
                      "colorFilter",
                      event.target
                        .value as ProcessingConfiguration["rendering"]["colorFilter"],
                    )
                  }
                >
                  <option value="none">None</option>
                  <option value="warm">Warm</option>
                  <option value="cool">Cool</option>
                  <option value="vivid">Vivid</option>
                  <option value="monochrome">Black &amp; white</option>
                </select>
                <label
                  className="flex justify-between text-xs text-[#9aa1ae]"
                  htmlFor="color-filter-strength"
                >
                  <span>Filter strength</span>
                  <span>{configuration.rendering.colorFilterStrength}%</span>
                </label>
                <input
                  id="color-filter-strength"
                  className="w-full accent-[#5c7cff]"
                  type="range"
                  min={0}
                  max={100}
                  step={1}
                  disabled={configuration.rendering.colorFilter === "none"}
                  value={configuration.rendering.colorFilterStrength}
                  aria-valuetext={`${configuration.rendering.colorFilterStrength}% strength`}
                  onChange={(event) =>
                    setRendering(
                      "colorFilterStrength",
                      Number(event.target.value),
                    )
                  }
                />
                <p className="text-xs leading-relaxed text-[#9aa1ae]">
                  0% keeps the original colors; 100% applies the full preset.
                  Color filters and overlays can be combined.{" "}
                  {onGenerate
                    ? "Applies to this sample only."
                    : "Save before starting a new run; approved final renders use the effects shown in their previews."}
                </p>
              </div>
              <label className="mt-4 block text-xs text-[#9aa1ae]">
                Trailing footage (seconds)
                <Input
                  className="mt-2"
                  type="number"
                  min={0}
                  max={3}
                  step={0.1}
                  disabled={existingClip}
                  value={configuration.rendering.trailingFootageMs / 1_000}
                  onChange={(event) =>
                    setRendering(
                      "trailingFootageMs",
                      Math.round(Number(event.target.value) * 1_000),
                    )
                  }
                />
                <span className="mt-2 block">
                  Adds up to this much footage after dialogue, stopping at the
                  next speech or scene cut.{" "}
                  {existingClip
                    ? "Existing clips keep their original ending."
                    : onGenerate
                      ? "Used by Auto when selecting scenes."
                      : "New runs only."}
                </span>
              </label>
              <div className="mt-4 grid grid-cols-2 gap-3">
                <MiniNumber
                  label="Scene threshold"
                  onChange={(value) => setRendering("sceneThreshold", value)}
                  step={0.01}
                  value={configuration.rendering.sceneThreshold}
                />
                <MiniNumber
                  label="Face sample (ms)"
                  onChange={(value) =>
                    setRendering("faceSampleIntervalMs", value)
                  }
                  value={configuration.rendering.faceSampleIntervalMs}
                />
              </div>
            </div>
            {!onGenerate && (
              <div
                className="rounded-[7px] border border-[#2b303b] p-5"
                id="publishing"
              >
                <div className="flex items-center justify-between">
                  <SectionLabel>Publishing</SectionLabel>
                  <span className="text-[11px] font-bold text-[#2bb489]">
                    IMMEDIATE
                  </span>
                </div>
                <p className="mt-4 text-sm font-bold text-white">
                  YouTube publisher
                </p>
              </div>
            )}
            <div className="rounded-[7px] border border-[#2b303b] bg-[#0d0f14] p-5">
              <SectionLabel>Configuration</SectionLabel>
              <RowLite
                label={onGenerate ? "Settings mode" : "Current revision"}
                value={onGenerate ? "Temporary" : String(revision)}
              />
              <RowLite
                label="Provider"
                value={configuration.selection.provider}
              />
              {onGenerate ? (
                <p className="mt-4 text-xs text-[#9aa1ae]">
                  Your saved defaults stay unchanged. Samples never enter review
                  or publication.
                </p>
              ) : (
                <RowLite label="Regeneration" value="Not available in MVP" />
              )}
            </div>
            <div className="mt-auto grid gap-2">
              <Button
                disabled={mutation.isPending || busy}
                size="lg"
                type="submit"
              >
                {onGenerate ? (
                  <FlaskConical className="size-4" />
                ) : (
                  <Save className="size-4" />
                )}
                {onGenerate
                  ? mutation.isPending
                    ? "Queuing…"
                    : busy
                      ? "Generating sample…"
                      : "Generate one sample"
                  : mutation.isPending
                    ? "Saving…"
                    : "Save new revision"}
              </Button>
              {saved ? (
                <p className="text-center text-xs text-[#2bb489]">
                  Saved as revision {revision}.
                </p>
              ) : null}
              {mutation.error ? (
                <p className="text-center text-xs text-[#f05b70]">
                  {mutation.error.message}
                </p>
              ) : null}
            </div>
          </aside>
        </div>
      </fieldset>
    </form>
  );
}

const selectClass =
  "h-11 w-[220px] rounded-[4px] border border-[#3a414e] bg-[#0d0f14] px-3 text-sm text-[#f5f7fb] outline-none focus:border-[#5f82ff]";
function SettingsCard({
  title,
  description,
  id,
  children,
}: {
  title: string;
  description: string;
  id: string;
  children: React.ReactNode;
}) {
  return (
    <section
      className="overflow-hidden rounded-[7px] border border-[#2b303b] bg-[#141720]"
      id={id}
    >
      <header className="border-b border-[#2b303b] px-[22px] py-5">
        <h2 className="text-lg font-black">{title}</h2>
        <p className="mt-1 text-[13px] text-[#aab1bf]">{description}</p>
      </header>
      {children}
    </section>
  );
}
function Row({
  label,
  hint,
  children,
}: {
  label: string;
  hint: string;
  children: React.ReactNode;
}) {
  return (
    <label className="flex flex-col gap-3 border-b border-[#2b303b] px-[22px] py-4 last:border-b-0 sm:flex-row sm:items-center">
      <span className="min-w-0 flex-1">
        <strong className="block text-[13px]">{label}</strong>
        <span className="mt-1 block text-xs text-[#9aa1ae]">{hint}</span>
      </span>
      <span className="w-full shrink-0 sm:w-[220px]">{children}</span>
    </label>
  );
}
function NumberInput({
  value,
  onChange,
  ...props
}: {
  value: number;
  onChange: (value: number) => void;
  min?: number;
  max?: number;
  step?: number;
}) {
  return (
    <Input
      {...props}
      onChange={(event) => onChange(Number(event.target.value))}
      type="number"
      value={value}
    />
  );
}
function CompactNumber({
  label,
  value,
  onChange,
  ...props
}: {
  label: string;
  value: number;
  onChange: (value: number) => void;
  min?: number;
  step?: number;
}) {
  return (
    <label className="bg-[#090a0e] p-4">
      <span className="text-[11px] text-[#9aa1ae] uppercase">{label}</span>
      <Input
        className="mt-2 text-lg font-black"
        {...props}
        onChange={(event) => onChange(Number(event.target.value))}
        type="number"
        value={value}
      />
    </label>
  );
}
function MiniNumber({
  label,
  value,
  onChange,
  step = 1,
}: {
  label: string;
  value: number;
  onChange: (value: number) => void;
  step?: number;
}) {
  return (
    <label className="text-[11px] text-[#9aa1ae]">
      {label}
      <Input
        className="mt-1"
        onChange={(event) => onChange(Number(event.target.value))}
        step={step}
        type="number"
        value={value}
      />
    </label>
  );
}
function RowLite({ label, value }: { label: string; value: string }) {
  return (
    <div className="mt-4 flex items-center justify-between gap-4 text-[13px]">
      <span className="text-[#aab1bf]">{label}</span>
      <strong className="truncate text-right text-white">{value}</strong>
    </div>
  );
}
