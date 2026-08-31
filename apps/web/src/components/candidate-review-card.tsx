"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  publicationMetadataSchema,
  type PublicationMetadata,
} from "@greenlight/contracts";
import { Check, Save, X } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import type { ReviewCandidate } from "@/lib/review-repository";

export function CandidateReviewCard({
  candidate,
  initialMetadata,
  editable,
}: {
  candidate: ReviewCandidate;
  initialMetadata: PublicationMetadata;
  editable: boolean;
}) {
  const router = useRouter();
  const [metadata, setMetadata] = useState(initialMetadata);
  const [tags, setTags] = useState(initialMetadata.tags.join(", "));
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const duration = Number(candidate.endMs) - Number(candidate.startMs);

  async function submit(action: "save_metadata" | "approve" | "reject") {
    setPending(action);
    setError(null);
    const parsedMetadata = publicationMetadataSchema.safeParse({
      ...metadata,
      tags: tags
        .split(",")
        .map((tag) => tag.trim())
        .filter(Boolean),
    });
    if (action !== "reject" && !parsedMetadata.success) {
      setError(
        parsedMetadata.error.issues[0]?.message ?? "Metadata is invalid.",
      );
      setPending(null);
      return;
    }
    if (action === "approve" && !candidate.preview) {
      setError("This candidate does not have a reviewable preview.");
      setPending(null);
      return;
    }
    const body =
      action === "reject"
        ? {
            action,
            expectedReviewRevision: candidate.reviewRevision,
          }
        : action === "save_metadata"
          ? {
              action,
              expectedMetadataRevision: candidate.publicationMetadataRevision,
              metadata: parsedMetadata.data,
            }
          : {
              action,
              expectedReviewRevision: candidate.reviewRevision,
              expectedMetadataRevision: candidate.publicationMetadataRevision,
              previewArtifactId: candidate.preview!.id,
              previewChecksum: candidate.preview!.checksum,
              metadata: parsedMetadata.data,
            };
    try {
      const response = await fetch(`/api/candidates/${candidate.id}`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      const result = (await response.json().catch(() => null)) as {
        detail?: string;
      } | null;
      if (!response.ok) {
        setError(result?.detail ?? "The review decision could not be saved.");
        return;
      }
      router.refresh();
    } catch {
      setError("The review decision could not be saved.");
    } finally {
      setPending(null);
    }
  }

  return (
    <Card className="overflow-hidden">
      <CardHeader className="border-b border-white/10 pb-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex items-center gap-2">
              <Badge>Clip {candidate.ordinal + 1}</Badge>
              <Badge
                className={
                  candidate.reviewStatus === "approved"
                    ? "border-emerald-400/30 text-emerald-300"
                    : candidate.reviewStatus === "rejected"
                      ? "border-red-400/30 text-red-300"
                      : "border-amber-400/30 text-amber-300"
                }
              >
                {candidate.reviewStatus}
              </Badge>
            </div>
            <h2 className="mt-3 text-xl font-semibold">{candidate.hook}</h2>
          </div>
          <p className="font-mono text-xs text-zinc-500">
            {formatDuration(Number(candidate.startMs))}–
            {formatDuration(Number(candidate.endMs))} ·{" "}
            {formatDuration(duration)}
          </p>
        </div>
      </CardHeader>
      <CardContent className="grid gap-6 pt-6 lg:grid-cols-[minmax(260px,0.72fr)_minmax(0,1.28fr)]">
        <div className="space-y-4">
          <div className="mx-auto aspect-[9/16] max-h-[660px] overflow-hidden rounded-xl border border-white/10 bg-black">
            {candidate.preview ? (
              <video
                className="h-full w-full object-contain"
                controls
                playsInline
                preload="metadata"
                src={candidate.preview.url}
              />
            ) : (
              <div className="flex h-full items-center justify-center p-6 text-center text-sm text-zinc-500">
                Preview artifact unavailable
              </div>
            )}
          </div>
          <div className="rounded-xl border border-white/10 bg-white/[0.025] p-4 text-sm">
            <p className="font-medium text-zinc-200">Why it was selected</p>
            <p className="mt-2 text-zinc-400">{candidate.selectionReason}</p>
            <p className="mt-4 text-xs text-zinc-500">
              Words {candidate.startWordIndex}–{candidate.endWordIndex - 1}
            </p>
          </div>
        </div>

        <div className="space-y-5">
          <section>
            <h3 className="text-sm font-semibold text-zinc-200">
              Transcript excerpt
            </h3>
            <blockquote className="mt-2 rounded-xl border-l-2 border-amber-300/60 bg-white/[0.025] p-4 text-sm leading-6 text-zinc-300">
              {candidate.transcriptExcerpt}
            </blockquote>
          </section>

          <section className="grid gap-4 rounded-xl border border-white/10 bg-white/[0.025] p-5">
            <div>
              <h3 className="text-sm font-semibold">Publication metadata</h3>
              <p className="mt-1 text-xs text-zinc-500">
                Approval authorizes final rendering and immediate publication
                when Phase 5 is connected.
              </p>
            </div>
            <label className="grid gap-1.5 text-xs text-zinc-400">
              Title
              <input
                className="rounded-md border border-white/15 bg-black/20 px-3 py-2 text-sm text-zinc-100"
                disabled={!editable}
                maxLength={100}
                onChange={(event) =>
                  setMetadata({ ...metadata, title: event.target.value })
                }
                value={metadata.title}
              />
            </label>
            <label className="grid gap-1.5 text-xs text-zinc-400">
              Description
              <textarea
                className="min-h-28 resize-y rounded-md border border-white/15 bg-black/20 px-3 py-2 text-sm text-zinc-100"
                disabled={!editable}
                maxLength={5_000}
                onChange={(event) =>
                  setMetadata({ ...metadata, description: event.target.value })
                }
                value={metadata.description}
              />
            </label>
            <div className="grid gap-4 sm:grid-cols-[1fr_8rem]">
              <label className="grid gap-1.5 text-xs text-zinc-400">
                Tags, comma separated
                <input
                  className="rounded-md border border-white/15 bg-black/20 px-3 py-2 text-sm text-zinc-100"
                  disabled={!editable}
                  onChange={(event) => setTags(event.target.value)}
                  value={tags}
                />
              </label>
              <label className="grid gap-1.5 text-xs text-zinc-400">
                Category ID
                <input
                  className="rounded-md border border-white/15 bg-black/20 px-3 py-2 text-sm text-zinc-100"
                  disabled={!editable}
                  inputMode="numeric"
                  onChange={(event) =>
                    setMetadata({ ...metadata, categoryId: event.target.value })
                  }
                  value={metadata.categoryId}
                />
              </label>
            </div>
            <div className="flex flex-col gap-3 text-sm text-zinc-300 sm:flex-row sm:gap-6">
              <label className="flex items-center gap-2">
                <input
                  checked={metadata.madeForKids}
                  disabled={!editable}
                  onChange={(event) =>
                    setMetadata({
                      ...metadata,
                      madeForKids: event.target.checked,
                    })
                  }
                  type="checkbox"
                />
                Made for kids
              </label>
              <label className="flex items-center gap-2">
                <input
                  checked={metadata.containsSyntheticMedia}
                  disabled={!editable}
                  onChange={(event) =>
                    setMetadata({
                      ...metadata,
                      containsSyntheticMedia: event.target.checked,
                    })
                  }
                  type="checkbox"
                />
                Contains synthetic media
              </label>
            </div>
          </section>

          {candidate.final || candidate.uploadStatus ? (
            <div className="rounded-xl border border-emerald-400/15 bg-emerald-950/10 p-4 text-sm text-emerald-200">
              Final render: {candidate.final ? "ready" : "pending"} ·
              Publication: {candidate.uploadStatus ?? "not queued"}
              {candidate.uploadError ? (
                <p className="mt-2 text-red-300">{candidate.uploadError}</p>
              ) : null}
            </div>
          ) : null}

          {editable ? (
            <div className="flex flex-wrap items-center justify-end gap-2">
              <Button
                className="border border-white/15 bg-white/5 text-zinc-100 hover:bg-white/10"
                disabled={pending !== null}
                onClick={() => submit("save_metadata")}
              >
                <Save className="mr-2 size-4" />
                {pending === "save_metadata" ? "Saving…" : "Save metadata"}
              </Button>
              <Button
                className="bg-red-300 text-red-950 hover:bg-red-200"
                disabled={pending !== null}
                onClick={() => submit("reject")}
              >
                <X className="mr-2 size-4" />
                {pending === "reject" ? "Rejecting…" : "Reject"}
              </Button>
              <Button
                className="bg-emerald-300 text-emerald-950 hover:bg-emerald-200"
                disabled={pending !== null || !candidate.preview}
                onClick={() => submit("approve")}
              >
                <Check className="mr-2 size-4" />
                {pending === "approve" ? "Approving…" : "Approve & publish"}
              </Button>
            </div>
          ) : null}
          {error ? (
            <p className="text-right text-sm text-red-300">{error}</p>
          ) : null}
        </div>
      </CardContent>
    </Card>
  );
}

function formatDuration(milliseconds: number) {
  const totalSeconds = Math.max(0, Math.round(milliseconds / 1_000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}:${seconds.toString().padStart(2, "0")}`;
}
