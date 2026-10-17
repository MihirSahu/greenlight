"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Play, Save, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useMemo, useState } from "react";

import {
  publicationMetadataSchema,
  type PublicationMetadata,
} from "@greenlight/contracts";

import { ReviewGateActions } from "@/components/review-gate-actions";
import { SectionLabel } from "@/components/dashboard-primitives";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  shouldSelectReviewCandidate,
  UNSAVED_REVIEW_CHANGES_MESSAGE,
} from "@/lib/review-draft";
import { needsSceneMetadata } from "@/lib/scene-metadata";
import { cn } from "@/lib/utils";
import type { ReviewCandidate, ReviewRun } from "@/lib/review-repository";

type CandidateWithDefaults = ReviewCandidate & {
  metadataDefaults: PublicationMetadata;
};
type ReviewStudioRun = Omit<ReviewRun, "candidates"> & {
  candidates: CandidateWithDefaults[];
};

export function ReviewStudio({ run }: { run: ReviewStudioRun }) {
  const editable = run.status === "waiting_for_review";
  const [selectedId, setSelectedId] = useState(
    run.candidates.find((candidate) => candidate.reviewStatus === "pending")
      ?.id ?? run.candidates[0]?.id,
  );
  const [busyCandidateId, setBusyCandidateId] = useState<string>();
  const [dirtyCandidateId, setDirtyCandidateId] = useState<string>();
  const candidate =
    run.candidates.find((item) => item.id === selectedId) ?? run.candidates[0];

  function selectCandidate(nextId: string) {
    if (
      !shouldSelectReviewCandidate({
        busyCandidateId,
        currentId: candidate?.id,
        dirtyCandidateId,
        nextId,
        confirmDiscard: () => window.confirm(UNSAVED_REVIEW_CHANGES_MESSAGE),
      })
    )
      return;
    setDirtyCandidateId((current) =>
      current === candidate?.id ? undefined : current,
    );
    setSelectedId(nextId);
  }

  const updateDirtyState = useCallback(
    (candidateId: string, dirty: boolean) => {
      setDirtyCandidateId((current) => {
        if (dirty) return candidateId;
        return current === candidateId ? undefined : current;
      });
    },
    [],
  );
  const updateBusyState = useCallback((candidateId: string, busy: boolean) => {
    setBusyCandidateId((current) => {
      if (busy) return candidateId;
      return current === candidateId ? undefined : current;
    });
  }, []);

  return (
    <main className="flex min-h-[calc(100vh-72px)] flex-col md:min-h-[calc(100vh-88px)] xl:h-[calc(100dvh-88px)] xl:min-h-0 xl:flex-row xl:overflow-hidden">
      <aside className="flex min-h-0 shrink-0 flex-col border-b border-[#303544] xl:w-[244px] xl:border-r xl:border-b-0">
        <div className="shrink-0 border-b border-[#303544] px-5 py-5 xl:px-[22px] xl:py-6">
          <SectionLabel>Review queue</SectionLabel>
          <div className="mt-2 flex items-baseline justify-between">
            <strong className="text-[28px] leading-8 font-black">
              {run.candidateCount} clips
            </strong>
            <span className="text-xs text-[#9aa1ae]">
              {run.approvedCount + run.rejectedCount} of {run.candidateCount}
            </span>
          </div>
        </div>
        <div className="flex min-h-0 overflow-x-auto xl:flex-1 xl:flex-col xl:overflow-x-hidden xl:overflow-y-auto xl:overscroll-contain">
          {run.candidates.map((item) => (
            <button
              className={cn(
                "flex min-w-[230px] shrink-0 gap-3 border-r border-[#303544] px-[18px] py-4 text-left xl:min-w-0 xl:border-r-0 xl:border-b",
                item.id === candidate?.id
                  ? "bg-[#5f82ff]"
                  : "bg-transparent hover:bg-[#141720]",
              )}
              disabled={
                busyCandidateId === candidate?.id && item.id !== candidate.id
              }
              key={item.id}
              onClick={() => selectCandidate(item.id)}
              type="button"
            >
              <span className="flex h-[52px] w-[76px] shrink-0 items-center justify-center rounded-[3px] bg-[#1c2029] text-xs font-bold">
                {formatDuration(Number(item.endMs) - Number(item.startMs))}
              </span>
              <span className="min-w-0">
                <span
                  className={cn(
                    "block text-[11px] font-bold tracking-[0.1em] uppercase",
                    item.id === candidate?.id
                      ? "text-[#dce5ff]"
                      : "text-[#8e96a5]",
                  )}
                >
                  Clip {String(item.ordinal + 1).padStart(2, "0")}
                </span>
                <span className="mt-1 line-clamp-2 block text-sm font-bold text-white">
                  {item.metadataDefaults.title}
                </span>
                <span className="mt-1 block text-[10px] uppercase opacity-70">
                  {item.reviewStatus}
                </span>
              </span>
            </button>
          ))}
        </div>
        <div className="mt-auto hidden shrink-0 px-[22px] py-5 text-xs text-[#777f8d] xl:block">
          {run.pendingCount} clips still need a decision.
        </div>
      </aside>

      {candidate ? (
        <>
          <PreviewPane candidate={candidate} run={run} />
          <DecisionPane
            candidate={candidate}
            editable={
              editable &&
              !(candidate.reviewStatus === "approved" && candidate.uploadStatus)
            }
            hasUnsavedChanges={dirtyCandidateId === candidate.id}
            key={candidate.id}
            onBusyChange={updateBusyState}
            onDirtyChange={updateDirtyState}
            run={run}
          />
        </>
      ) : (
        <div className="flex flex-1 flex-col items-center justify-center gap-5 px-5 text-sm text-[#777f8d]">
          <p>No review candidates are available.</p>
          <ReviewGateActions
            candidateActionPending={false}
            hasUnsavedChanges={false}
            pendingCount={0}
            runId={run.id}
            runStateRevision={run.stateRevision}
            waitingForReview={editable}
          />
        </div>
      )}
    </main>
  );
}

function PreviewPane({
  candidate,
  run,
}: {
  candidate: CandidateWithDefaults;
  run: ReviewStudioRun;
}) {
  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col gap-[22px] px-5 py-7 md:px-[30px] xl:overflow-y-auto">
      <header className="flex shrink-0 flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <SectionLabel>
            {run.sourcePath.split("/").at(-1)} · Clip{" "}
            {String(candidate.ordinal + 1).padStart(2, "0")}
          </SectionLabel>
          <h1 className="mt-1 text-3xl font-black tracking-[-0.035em]">
            Clip review
          </h1>
        </div>
        <span className="text-[13px] text-[#9aa1ae]">
          {formatTimestamp(Number(candidate.startMs))}—
          {formatTimestamp(Number(candidate.endMs))}
        </span>
      </header>
      <div className="relative flex min-h-[420px] flex-1 xl:min-h-[240px] items-center justify-center overflow-hidden rounded-md bg-[#111620] p-5">
        {candidate.preview ? (
          <video
            className="h-full max-h-[620px] max-w-full rounded object-contain"
            controls
            playsInline
            preload="metadata"
            src={candidate.preview.url}
          />
        ) : (
          <div className="text-sm text-[#777f8d]">
            Preview artifact unavailable
          </div>
        )}
        <Badge className="absolute top-5 right-5 bg-[#090a0e]/75">
          9:16 preview
        </Badge>
      </div>
      <div className="shrink-0 rounded-md border-l-2 border-[#5f82ff] bg-[#141720] px-4 py-3">
        <p className="line-clamp-3 text-sm leading-6 text-[#dce1ea]">
          {candidate.transcriptExcerpt}
        </p>
      </div>
    </section>
  );
}

function DecisionPane({
  candidate,
  editable,
  hasUnsavedChanges,
  onBusyChange,
  onDirtyChange,
  run,
}: {
  candidate: CandidateWithDefaults;
  editable: boolean;
  hasUnsavedChanges: boolean;
  onBusyChange: (candidateId: string, busy: boolean) => void;
  onDirtyChange: (candidateId: string, dirty: boolean) => void;
  run: ReviewStudioRun;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const [metadata, setMetadata] = useState(candidate.metadataDefaults);
  const [tags, setTags] = useState(candidate.metadataDefaults.tags.join(", "));
  const [reviewRevision, setReviewRevision] = useState(
    candidate.reviewRevision,
  );
  const [metadataRevision, setMetadataRevision] = useState(
    candidate.publicationMetadataRevision,
  );

  const mutation = useMutation({
    onMutate: () => onBusyChange(candidate.id, true),
    mutationFn: async (
      action: "save_metadata" | "approve" | "reject" | "generate_metadata",
    ) => {
      const parsed = publicationMetadataSchema.safeParse({
        ...metadata,
        tags: tags
          .split(",")
          .map((tag) => tag.trim())
          .filter(Boolean),
      });
      if (
        action !== "reject" &&
        action !== "generate_metadata" &&
        !parsed.success
      )
        throw new Error(
          parsed.error.issues[0]?.message ?? "Metadata is invalid.",
        );
      if (action === "approve" && !candidate.preview)
        throw new Error("This candidate does not have a reviewable preview.");
      const payload =
        action === "generate_metadata"
          ? {
              expectedReviewRevision: reviewRevision,
              expectedMetadataRevision: metadataRevision,
              replaceExisting: !needsSceneMetadata(candidate),
            }
          : action === "reject"
            ? { action, expectedReviewRevision: reviewRevision }
            : action === "save_metadata"
              ? {
                  action,
                  expectedMetadataRevision: metadataRevision,
                  metadata: parsed.data,
                }
              : {
                  action,
                  expectedReviewRevision: reviewRevision,
                  expectedMetadataRevision: metadataRevision,
                  previewArtifactId: candidate.preview!.id,
                  previewChecksum: candidate.preview!.checksum,
                  metadata: parsed.data,
                };
      const response = await fetch(
        `/api/candidates/${candidate.id}${action === "generate_metadata" ? "/metadata" : ""}`,
        {
          method: action === "generate_metadata" ? "POST" : "PATCH",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(payload),
        },
      );
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(
          body?.detail ?? "The review decision could not be saved.",
        );
      }
      return (await response.json()) as {
        reviewRevision: number;
        publicationMetadataRevision: number;
        metadata?: PublicationMetadata;
      };
    },
    onSuccess: async (result) => {
      if (result.metadata) {
        setMetadata(result.metadata);
        setTags(result.metadata.tags.join(", "));
      }
      setReviewRevision(result.reviewRevision);
      setMetadataRevision(result.publicationMetadataRevision);
      onDirtyChange(candidate.id, false);
      await client.invalidateQueries({ queryKey: ["reviews", run.id] });
      router.refresh();
    },
    onSettled: () => onBusyChange(candidate.id, false),
  });
  const busy = mutation.isPending;
  const reasonTags = useMemo(() => metadata.tags.slice(0, 3), [metadata.tags]);

  return (
    <aside className="flex min-h-0 w-full shrink-0 flex-col border-t border-[#2b303b] bg-[#090a0e] xl:w-[378px] xl:overflow-y-auto xl:border-t-0">
      <div className="border-b border-[#2b303b] px-[26px] pb-[22px] pt-7">
        <SectionLabel>Review decision</SectionLabel>
        <p className="mt-2 text-[28px] leading-8 font-black tracking-[-0.035em]">
          Publish what’s worth keeping.
        </p>
      </div>
      <div className="flex flex-col gap-3.5 px-[26px] py-[22px]">
        {busy && mutation.variables === "generate_metadata" ? (
          <p role="status" className="text-sm text-[#9aa1ae]">
            Writing scene title and description…
          </p>
        ) : null}
        <Field label="Title">
          <Input
            disabled={!editable || busy}
            maxLength={100}
            onChange={(event) => {
              setMetadata({ ...metadata, title: event.target.value });
              onDirtyChange(candidate.id, true);
            }}
            value={metadata.title}
          />
          {candidate.preview?.bannerTitle && (
            <p className="mt-2 text-xs leading-relaxed text-[#9aa1ae]">
              Video banner: {candidate.preview.bannerTitle}. Publication title
              edits do not change the text baked into this preview.
            </p>
          )}
        </Field>
        <Field label="Description">
          <Textarea
            disabled={!editable || busy}
            maxLength={5_000}
            onChange={(event) => {
              setMetadata({ ...metadata, description: event.target.value });
              onDirtyChange(candidate.id, true);
            }}
            value={metadata.description}
          />
        </Field>
        <Field label="Tags">
          <Input
            disabled={!editable || busy}
            onChange={(event) => {
              setTags(event.target.value);
              onDirtyChange(candidate.id, true);
            }}
            value={tags}
          />
        </Field>
        <details className="rounded-[4px] border border-[#2b303b] bg-[#0d0f14] p-3">
          <summary className="cursor-pointer text-[11px] font-bold tracking-[0.1em] text-[#9aa1ae] uppercase">
            Publication declarations
          </summary>
          <div className="mt-4 grid gap-4">
            <Field label="YouTube category ID">
              <Input
                disabled={!editable || busy}
                inputMode="numeric"
                onChange={(event) => {
                  setMetadata({
                    ...metadata,
                    categoryId: event.target.value,
                  });
                  onDirtyChange(candidate.id, true);
                }}
                value={metadata.categoryId}
              />
            </Field>
            <DeclarationToggle
              checked={metadata.madeForKids}
              disabled={!editable || busy}
              label="Made for kids"
              onChange={(checked) => {
                setMetadata({ ...metadata, madeForKids: checked });
                onDirtyChange(candidate.id, true);
              }}
            />
            <DeclarationToggle
              checked={metadata.containsSyntheticMedia}
              disabled={!editable || busy}
              label="Contains synthetic media"
              onChange={(checked) => {
                setMetadata({
                  ...metadata,
                  containsSyntheticMedia: checked,
                });
                onDirtyChange(candidate.id, true);
              }}
            />
          </div>
        </details>
      </div>
      <div className="border-y border-[#2b303b] px-[26px] py-[18px]">
        <SectionLabel>Why it works</SectionLabel>
        <p className="mt-2 text-sm leading-[21px] text-[#dce1ea]">
          {candidate.selectionReason}
        </p>
        {reasonTags.length ? (
          <div className="mt-3 flex flex-wrap gap-2">
            {reasonTags.map((tag) => (
              <Badge key={tag}>{tag}</Badge>
            ))}
          </div>
        ) : null}
      </div>
      <div className="mt-auto flex flex-col gap-2.5 px-[26px] py-[22px]">
        {editable ? (
          <>
            <Button
              disabled={busy || !candidate.preview}
              onClick={() => mutation.mutate("approve")}
              size="lg"
            >
              <Check className="size-4" />
              {mutation.variables === "approve" && busy
                ? "Approving…"
                : "Approve & publish"}
            </Button>
            <div className="grid grid-cols-2 gap-2.5">
              <Button
                disabled={busy}
                onClick={() => mutation.mutate("save_metadata")}
                variant="secondary"
              >
                <Save className="size-4" />
                Save
              </Button>
              <Button
                disabled={busy}
                onClick={() => mutation.mutate("reject")}
                variant="outline"
              >
                <X className="size-4" />
                Reject clip
              </Button>
            </div>
            {candidate.reviewStatus === "pending" ? (
              <Button
                disabled={busy}
                variant="outline"
                onClick={() => {
                  if (
                    window.confirm(
                      "Replace this clip's title, description, and tags with AI-generated English metadata? Saved and unsaved edits to these fields will be replaced.",
                    )
                  ) {
                    mutation.mutate("generate_metadata");
                  }
                }}
              >
                Regenerate English metadata
              </Button>
            ) : null}
          </>
        ) : (
          <p className="rounded border border-[#2b303b] p-3 text-center text-xs text-[#9aa1ae]">
            Review decisions are read-only.
          </p>
        )}
        {mutation.error ? (
          <p className="text-center text-xs text-[#f05b70]">
            {mutation.error.message}
          </p>
        ) : null}
        <ReviewGateActions
          candidateActionPending={busy}
          hasUnsavedChanges={hasUnsavedChanges}
          pendingCount={run.pendingCount}
          runId={run.id}
          runStateRevision={run.stateRevision}
          waitingForReview={run.status === "waiting_for_review"}
        />
      </div>
    </aside>
  );
}

function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <label className="grid gap-1.5">
      <span className="text-[11px] font-bold tracking-[0.1em] text-[#9aa1ae] uppercase">
        {label}
      </span>
      {children}
    </label>
  );
}

function DeclarationToggle({
  checked,
  disabled,
  label,
  onChange,
}: {
  checked: boolean;
  disabled: boolean;
  label: string;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex items-center justify-between gap-4 text-sm text-[#dce1ea]">
      {label}
      <input
        checked={checked}
        className="size-4 accent-[#5f82ff]"
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        type="checkbox"
      />
    </label>
  );
}
function formatDuration(milliseconds: number) {
  const seconds = Math.max(0, Math.round(milliseconds / 1_000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}
function formatTimestamp(milliseconds: number) {
  const seconds = Math.max(0, milliseconds / 1_000);
  const hours = Math.floor(seconds / 3_600);
  const minutes = Math.floor((seconds % 3_600) / 60);
  return `${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}:${(seconds % 60).toFixed(1).padStart(4, "0")}`;
}
