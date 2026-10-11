"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  sampleClipListSchema,
  sampleListSchema,
  sampleSchema,
  sourceListSchema,
  type ProcessingConfiguration,
  type Sample,
  type Source,
} from "@greenlight/contracts";
import { SettingsForm } from "@/components/settings-form";
import { Button } from "@/components/ui/button";
import { fileName } from "@/components/dashboard-primitives";

async function fetchJson(url: string, init?: RequestInit): Promise<unknown> {
  const response = await fetch(url, init);
  const value = await response.json();
  if (!response.ok) throw new Error(value?.detail ?? "Sample request failed");
  return value;
}

const selectClass =
  "mt-2 h-11 w-full rounded border border-[#3a414e] bg-[#0d0f14] px-3 text-sm text-white";
const active = (sample: Sample) =>
  sample.status === "queued" || sample.status === "running";
const time = (ms: number) =>
  `${Math.floor(ms / 60000)}:${String(Math.floor(ms / 1000) % 60).padStart(2, "0")}`;

export function SampleStudio({
  initialConfiguration,
  initialRevision,
  defaultLocalModel,
  initialSources,
  totalSources,
  initialSamples,
}: {
  initialConfiguration: ProcessingConfiguration;
  initialRevision: number;
  defaultLocalModel: string;
  initialSources: Source[];
  totalSources: number;
  initialSamples: Sample[];
}) {
  const client = useQueryClient();
  const [sources, setSources] = useState(initialSources);
  const [sourceId, setSourceId] = useState(initialSources[0]?.id ?? "");
  const [mode, setMode] = useState<"existing" | "auto">("auto");
  const [goal, setGoal] = useState<"best_overall" | "most_action">(
    "best_overall",
  );
  const [quality, setQuality] = useState<"preview" | "final">("preview");
  const [candidateId, setCandidateId] = useState("");
  const [clipOffset, setClipOffset] = useState(0);
  const [configuration, setConfiguration] = useState(initialConfiguration);
  const [reset, setReset] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(
    initialSamples[0]?.id ?? null,
  );
  const samples = useQuery({
    queryKey: ["samples"],
    initialData: { items: initialSamples },
    queryFn: async () =>
      sampleListSchema.parse(await fetchJson("/api/samples")),
    refetchInterval: (query) =>
      query.state.data?.items.some(active) ? 2000 : 10000,
  });
  const clips = useQuery({
    queryKey: ["sample-clips", sourceId, clipOffset],
    enabled: Boolean(sourceId),
    queryFn: async () =>
      sampleClipListSchema.parse(
        await fetchJson(
          `/api/sources/${sourceId}/sample-clips?offset=${clipOffset}`,
        ),
      ),
  });
  const selected = samples.data.items.find(
    (sample) => sample.id === selectedId,
  );
  const generate = useMutation({
    mutationFn: async ({
      values,
      excludeSampleId,
    }: {
      values: ProcessingConfiguration;
      excludeSampleId?: string;
    }) => {
      if (!sourceId) throw new Error("Choose a source first");
      if (mode === "existing" && !candidateId)
        throw new Error("Choose an existing clip, or use Auto");
      return sampleSchema.parse(
        await fetchJson("/api/samples", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({
            sourceId,
            mode,
            goal,
            quality,
            candidateId: mode === "existing" ? candidateId : null,
            configuration: values,
            excludeSampleId,
          }),
        }),
      );
    },
    onSuccess: (sample) => {
      client.setQueryData(["samples"], {
        items: [sample, ...samples.data.items],
      });
      setSelectedId(sample.id);
    },
  });
  const remove = useMutation({
    mutationFn: (id: string) =>
      fetchJson(`/api/samples/${id}`, {
        method: "DELETE",
        headers: { "content-type": "application/json" },
      }),
    onSuccess: async () => {
      setSelectedId(null);
      await client.invalidateQueries({ queryKey: ["samples"] });
    },
  });
  const moreSources = useMutation({
    mutationFn: async () =>
      sourceListSchema.parse(
        await fetchJson(`/api/samples/sources?offset=${sources.length}`),
      ),
    onSuccess: (page) => setSources((current) => [...current, ...page.items]),
  });
  const busy = generate.isPending || samples.data.items.some(active);

  return (
    <SettingsForm
      key={reset}
      initialConfiguration={initialConfiguration}
      initialRevision={initialRevision}
      defaultLocalModel={defaultLocalModel}
      existingClip={mode === "existing"}
      sampleQuality={quality}
      busy={busy || !sourceId}
      onConfigurationChange={setConfiguration}
      onGenerate={async (values) => {
        await generate.mutateAsync({ values });
      }}
      controls={
        <section className="rounded-lg border border-[#2b303b] bg-[#141720] p-5">
          <h2 className="text-lg font-bold">Generate one sample</h2>
          <p className="mt-2 text-sm text-[#aab1bf]">
            Start from your saved settings, experiment here, and watch one clip.
            Changes on this page never update your defaults.
          </p>
          <fieldset
            disabled={busy}
            className="mt-5 grid gap-4 md:grid-cols-2 xl:grid-cols-4"
          >
            <label className="text-xs text-[#9aa1ae]">
              Source
              <select
                aria-label="Sample source"
                className={selectClass}
                value={sourceId}
                onChange={(event) => {
                  setSourceId(event.target.value);
                  setCandidateId("");
                  setClipOffset(0);
                }}
              >
                <option value="" disabled>
                  Choose a source
                </option>
                {sources.map((source) => (
                  <option key={source.id} value={source.id}>
                    {fileName(source.originalPath)}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-xs text-[#9aa1ae]">
              Selection
              <select
                aria-label="Sample selection"
                className={selectClass}
                value={mode}
                onChange={(event) => setMode(event.target.value as typeof mode)}
              >
                <option value="existing">Existing clip</option>
                <option value="auto">Auto</option>
              </select>
            </label>
            {mode === "auto" ? (
              <label className="text-xs text-[#9aa1ae]">
                Auto preference
                <select
                  className={selectClass}
                  value={goal}
                  onChange={(event) =>
                    setGoal(event.target.value as typeof goal)
                  }
                >
                  <option value="best_overall">Best overall</option>
                  <option value="most_action">Most action</option>
                </select>
              </label>
            ) : (
              <label className="text-xs text-[#9aa1ae]">
                Existing clip
                <select
                  className={selectClass}
                  value={candidateId}
                  onChange={(event) => setCandidateId(event.target.value)}
                >
                  <option value="">Choose a clip</option>
                  {clips.data?.items.map((clip) => (
                    <option key={clip.id} value={clip.id}>
                      {time(clip.startMs)}–{time(clip.endMs)} · {clip.title}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="text-xs text-[#9aa1ae]">
              Output quality
              <select
                className={selectClass}
                value={quality}
                onChange={(event) =>
                  setQuality(event.target.value as typeof quality)
                }
              >
                <option value="preview">Quick preview · 360 × 640</option>
                <option value="final">Final quality · 1080 × 1920</option>
              </select>
            </label>
          </fieldset>
          {mode === "auto" ? (
            <p className="mt-4 text-xs leading-relaxed text-[#9aa1ae]">
              The first Auto run may transcribe and analyze the whole source.
              Most action scans visual motion and checks scene storyboards; it
              can select scenes without dialogue. Auto sends transcript excerpts
              and sampled scene images to the configured OpenAI selection model.
              Compatible analysis is cached; changing visual settings reuses the
              selected scene.
            </p>
          ) : (
            <div className="mt-4 text-xs text-[#9aa1ae]">
              {clips.isPending
                ? "Loading existing clips…"
                : clips.error
                  ? clips.error.message
                  : !clips.data?.total
                    ? "No clips exist for this source yet. Choose Auto to generate a sample directly from the source."
                    : `${clips.data.total} existing clips`}
              {clips.data && clips.data.total > 100 ? (
                <div className="mt-2 flex gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busy || clipOffset === 0}
                    onClick={() => {
                      setClipOffset((value) => value - 100);
                      setCandidateId("");
                    }}
                  >
                    Previous clips
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={busy || clipOffset + 100 >= clips.data.total}
                    onClick={() => {
                      setClipOffset((value) => value + 100);
                      setCandidateId("");
                    }}
                  >
                    More clips
                  </Button>
                </div>
              ) : null}
            </div>
          )}
          <div className="mt-4 flex flex-wrap gap-2">
            <Button
              type="submit"
              disabled={
                busy || !sourceId || (mode === "existing" && !candidateId)
              }
            >
              {busy ? "Generating sample…" : "Generate one sample"}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => {
                setConfiguration(initialConfiguration);
                setReset((value) => value + 1);
              }}
            >
              Reset temporary settings
            </Button>
            {sources.length < totalSources ? (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={moreSources.isPending}
                onClick={() => moreSources.mutate()}
              >
                Load more sources
              </Button>
            ) : null}
          </div>
          {!sources.length ? (
            <p className="mt-4 text-sm text-[#9aa1ae]">
              Add a source on the Sources page first.
            </p>
          ) : null}
          {generate.error || moreSources.error ? (
            <p role="alert" className="mt-4 text-sm text-[#f05b70]">
              {generate.error?.message ?? moreSources.error?.message}
            </p>
          ) : null}
        </section>
      }
      result={
        <section className="grid gap-5 rounded-lg border border-[#2b303b] p-5 lg:grid-cols-[minmax(0,1fr)_300px]">
          <div>
            <h2 className="text-lg font-bold">
              {selected?.title ?? "Sample preview"}
            </h2>
            {selected ? (
              <>
                <p aria-live="polite" className="mt-2 text-sm text-[#9aa1ae]">
                  {selected.stage}
                  {selected.status === "queued"
                    ? " · Samples wait while another job is processing or global processing is paused."
                    : ""}
                </p>
                {selected.videoAvailable ? (
                  <video
                    key={selected.id}
                    className="mx-auto mt-4 max-h-[620px] w-full rounded bg-black"
                    controls
                    preload="metadata"
                    src={`/api/samples/${selected.id}/video`}
                  />
                ) : null}
                {selected.reason ? (
                  <p className="mt-4 text-sm text-[#c4cad5]">
                    {selected.reason}
                  </p>
                ) : null}
                {selected.startMs !== null && selected.endMs !== null ? (
                  <p className="mt-2 text-xs text-[#9aa1ae]">
                    {time(selected.startMs)}–{time(selected.endMs)} ·{" "}
                    {selected.quality === "final"
                      ? "Final quality"
                      : "Quick preview"}{" "}
                    ·{" "}
                    {fileName(
                      sources.find((source) => source.id === selected.sourceId)
                        ?.originalPath ?? selected.sourceId,
                    )}
                  </p>
                ) : null}
                {selected.error ? (
                  <p role="alert" className="mt-3 text-sm text-[#f05b70]">
                    {selected.error}
                  </p>
                ) : null}
                <div className="mt-4 flex gap-2">
                  {selected.status === "completed" &&
                  selected.mode === "auto" &&
                  selected.sourceId === sourceId &&
                  mode === "auto" ? (
                    <Button
                      type="button"
                      variant="outline"
                      disabled={busy}
                      onClick={() =>
                        generate.mutate({
                          values: configuration,
                          excludeSampleId: selected.id,
                        })
                      }
                    >
                      Pick another scene
                    </Button>
                  ) : null}
                  {!active(selected) ? (
                    <Button
                      type="button"
                      variant="outline"
                      disabled={remove.isPending}
                      onClick={() => remove.mutate(selected.id)}
                    >
                      Delete sample
                    </Button>
                  ) : null}
                </div>
              </>
            ) : (
              <p className="mt-3 text-sm text-[#9aa1ae]">
                Choose a source and settings, then click Generate one sample.
              </p>
            )}
            {remove.error || samples.error ? (
              <p role="alert" className="mt-3 text-sm text-[#f05b70]">
                {remove.error?.message ?? samples.error?.message}
              </p>
            ) : null}
          </div>
          <div className="border-t border-[#2b303b] pt-4 lg:border-t-0 lg:border-l lg:pl-5 lg:pt-0">
            <h3 className="text-sm font-bold">Recent samples</h3>
            <div className="mt-3 max-h-[420px] space-y-2 overflow-y-auto">
              {samples.data.items.map((sample) => (
                <button
                  type="button"
                  key={sample.id}
                  aria-pressed={sample.id === selectedId}
                  onClick={() => setSelectedId(sample.id)}
                  className={`block w-full rounded border p-3 text-left text-sm ${sample.id === selectedId ? "border-[#5f82ff]" : "border-[#2b303b]"}`}
                >
                  <strong className="block truncate">
                    {sample.title ??
                      fileName(
                        sources.find((source) => source.id === sample.sourceId)
                          ?.originalPath ?? "Sample",
                      )}
                  </strong>
                  <span className="mt-1 block text-xs text-[#9aa1ae]">
                    {sample.status} ·{" "}
                    {sample.mode === "existing"
                      ? "Existing clip"
                      : sample.goal === "most_action"
                        ? "Most action"
                        : "Best overall"}
                  </span>
                </button>
              ))}
              {!samples.data.items.length ? (
                <p className="text-xs text-[#9aa1ae]">No samples yet.</p>
              ) : null}
            </div>
          </div>
        </section>
      }
    />
  );
}
