"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Save } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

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
}: {
  defaultLocalModel: string;
  initialRevision: number;
  initialConfiguration: ProcessingConfiguration;
}) {
  const client = useQueryClient();
  const router = useRouter();
  const [revision, setRevision] = useState(initialRevision);
  const [configuration, setConfiguration] = useState(initialConfiguration);
  const [localModel, setLocalModel] = useState(() =>
    localTranscriptionModel(initialConfiguration, defaultLocalModel),
  );
  const [saved, setSaved] = useState(false);
  const mutation = useMutation({
    mutationFn: async () => {
      setSaved(false);
      const parsed = processingConfigurationSchema.safeParse(configuration);
      if (!parsed.success)
        throw new Error(
          parsed.error.issues[0]?.message ?? "Settings are invalid.",
        );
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
      <fieldset className="contents" disabled={mutation.isPending}>
        <div className="grid w-full min-w-0 gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
          <div className="flex min-w-0 flex-col gap-[18px]">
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
                        model: provider === "openai" ? "whisper-1" : localModel,
                        localModel:
                          current.transcription.provider === "faster-whisper" &&
                          current.transcription.model.trim()
                            ? current.transcription.model
                            : localModel,
                      },
                    }));
                  }}
                  value={configuration.transcription.provider}
                >
                  <option value="faster-whisper">Local · faster-whisper</option>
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
              <Row hint="Blank means automatic detection" label="Language">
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
                      onChange={(value) => setTranscription("beamSize", value)}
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
                  onChange={(value) => setSelection("warningThreshold", value)}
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
                    onChange={(value) => setSelection("chunkSizeWords", value)}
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
          </div>

          <aside className="flex flex-col gap-[18px]">
            <div
              className="rounded-[7px] border border-[#2b303b] bg-[#141720] p-5"
              id="preview-and-captions"
            >
              <SectionLabel>Preview & captions</SectionLabel>
              <RowLite label="Canvas" value="1080 × 1920" />
              <RowLite
                label="Caption preset"
                value={configuration.rendering.captionPreset}
              />
              <label className="mt-5 block text-xs text-[#9aa1ae]">
                Framing mode
                <select
                  className={`${selectClass} mt-2 w-full`}
                  onChange={(event) =>
                    setRendering(
                      "framingMode",
                      event.target
                        .value as ProcessingConfiguration["rendering"]["framingMode"],
                    )
                  }
                  value={configuration.rendering.framingMode}
                >
                  <option value="center_crop">Center crop</option>
                  <option value="single_face_tracking">
                    Single-face tracking
                  </option>
                </select>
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
            <div className="rounded-[7px] border border-[#2b303b] bg-[#0d0f14] p-5">
              <SectionLabel>Configuration</SectionLabel>
              <RowLite label="Current revision" value={String(revision)} />
              <RowLite
                label="Provider"
                value={configuration.selection.provider}
              />
              <RowLite label="Regeneration" value="Not available in MVP" />
            </div>
            <div className="mt-auto grid gap-2">
              <Button disabled={mutation.isPending} size="lg" type="submit">
                <Save className="size-4" />
                {mutation.isPending ? "Saving…" : "Save new revision"}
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
