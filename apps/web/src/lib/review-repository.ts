import "server-only";
import { createHash } from "node:crypto";

import {
  artifacts,
  clipCandidates,
  sources,
  workflowEvents,
  workflowRuns,
  youtubeUploads,
} from "@greenlight/database";
import type {
  CandidateReviewAction,
  PublicationMetadata,
} from "@greenlight/contracts";
import { and, asc, desc, eq, inArray, sql } from "drizzle-orm";

import { database } from "./database";
import { artifactMatchesChecksum } from "./artifact-files";

export class ReviewNotFoundError extends Error {}
export class ReviewConflictError extends Error {}

export type ReviewArtifact = {
  id: string;
  checksum: string;
  createdAt: Date;
  url: string;
  bannerTitle?: string | null;
};

export type ReviewCandidate = {
  id: string;
  ordinal: number;
  startWordIndex: number;
  endWordIndex: number;
  startMs: string;
  endMs: string;
  transcriptExcerpt: string;
  selectionReason: string;
  hook: string;
  topicalTags: string[];
  provenance: Record<string, unknown>;
  boundaryMetadata: Record<string, unknown>;
  reviewStatus: "pending" | "approved" | "rejected";
  reviewRevision: number;
  publicationMetadata: Record<string, unknown>;
  publicationMetadataRevision: number;
  publicationAuthorizedAt: Date | null;
  preview: ReviewArtifact | null;
  final: ReviewArtifact | null;
  uploadStatus: string | null;
  uploadError: string | null;
};

export type ReviewRunSummary = {
  id: string;
  sourceId: string;
  sourcePath: string;
  status: string;
  currentNode: string | null;
  stateRevision: number;
  requestedAt: Date;
  candidateCount: number;
  pendingCount: number;
  approvedCount: number;
  rejectedCount: number;
};

export type ReviewEvent = {
  id: number;
  graphNode: string | null;
  eventType: string;
  actor: string;
  payload: Record<string, unknown>;
  occurredAt: Date;
};

export type ReviewRun = ReviewRunSummary & {
  error: string | null;
  candidates: ReviewCandidate[];
  events: ReviewEvent[];
};

export async function listReviewRuns(): Promise<ReviewRunSummary[]> {
  const rows = await database.db
    .select({
      id: workflowRuns.id,
      sourceId: workflowRuns.sourceId,
      sourcePath: sources.originalPath,
      status: workflowRuns.status,
      currentNode: workflowRuns.currentNode,
      stateRevision: workflowRuns.stateRevision,
      requestedAt: workflowRuns.requestedAt,
      candidateCount: sql<number>`count(${clipCandidates.id})::integer`,
      pendingCount: sql<number>`count(${clipCandidates.id}) filter (where ${clipCandidates.reviewStatus} = 'pending')::integer`,
      approvedCount: sql<number>`count(${clipCandidates.id}) filter (where ${clipCandidates.reviewStatus} = 'approved')::integer`,
      rejectedCount: sql<number>`count(${clipCandidates.id}) filter (where ${clipCandidates.reviewStatus} = 'rejected')::integer`,
    })
    .from(workflowRuns)
    .innerJoin(sources, eq(sources.id, workflowRuns.sourceId))
    .leftJoin(clipCandidates, eq(clipCandidates.workflowRunId, workflowRuns.id))
    .where(sql`${workflowRuns.currentNode} IS DISTINCT FROM 'clips_deleted'`)
    .groupBy(workflowRuns.id, sources.originalPath)
    .orderBy(
      sql`case when ${workflowRuns.status} = 'waiting_for_review' then 0 else 1 end`,
      desc(workflowRuns.requestedAt),
    );

  return rows;
}

export async function getReviewRun(runId: string): Promise<ReviewRun> {
  const [run] = await database.db
    .select({
      id: workflowRuns.id,
      sourceId: workflowRuns.sourceId,
      sourcePath: sources.originalPath,
      status: workflowRuns.status,
      currentNode: workflowRuns.currentNode,
      stateRevision: workflowRuns.stateRevision,
      requestedAt: workflowRuns.requestedAt,
      error: workflowRuns.error,
    })
    .from(workflowRuns)
    .innerJoin(sources, eq(sources.id, workflowRuns.sourceId))
    .where(
      and(
        eq(workflowRuns.id, runId),
        sql`${workflowRuns.currentNode} IS DISTINCT FROM 'clips_deleted'`,
      ),
    )
    .limit(1);
  if (!run) {
    throw new ReviewNotFoundError("Review workflow not found");
  }

  const [candidateRows, artifactRows, uploadRows, eventRows] =
    await Promise.all([
      database.db
        .select()
        .from(clipCandidates)
        .where(eq(clipCandidates.workflowRunId, runId))
        .orderBy(asc(clipCandidates.ordinal)),
      database.db
        .select({
          id: artifacts.id,
          candidateId: artifacts.clipCandidateId,
          type: artifacts.artifactType,
          metadata: artifacts.metadata,
          checksum: artifacts.checksum,
          createdAt: artifacts.createdAt,
        })
        .from(artifacts)
        .where(
          and(
            eq(artifacts.workflowRunId, runId),
            eq(artifacts.retained, true),
            inArray(artifacts.artifactType, ["preview_video", "final_video"]),
          ),
        )
        .orderBy(desc(artifacts.createdAt), desc(artifacts.id)),
      database.db
        .select({
          candidateId: youtubeUploads.clipCandidateId,
          status: youtubeUploads.status,
          error: youtubeUploads.error,
        })
        .from(youtubeUploads)
        .where(eq(youtubeUploads.workflowRunId, runId)),
      database.db
        .select({
          id: workflowEvents.id,
          graphNode: workflowEvents.graphNode,
          eventType: workflowEvents.eventType,
          actor: workflowEvents.actor,
          payload: workflowEvents.payload,
          occurredAt: workflowEvents.occurredAt,
        })
        .from(workflowEvents)
        .where(eq(workflowEvents.workflowRunId, runId))
        .orderBy(desc(workflowEvents.occurredAt), desc(workflowEvents.id))
        .limit(100),
    ]);

  const artifactByCandidate = new Map<
    string,
    { preview?: ReviewArtifact; final?: ReviewArtifact }
  >();
  for (const artifact of artifactRows) {
    if (!artifact.candidateId) continue;
    const current = artifactByCandidate.get(artifact.candidateId) ?? {};
    const key = artifact.type === "preview_video" ? "preview" : "final";
    current[key] ??= {
      id: artifact.id,
      checksum: artifact.checksum,
      createdAt: artifact.createdAt,
      url: `/api/artifacts/${artifact.id}`,
      bannerTitle:
        typeof artifact.metadata?.bannerTitle === "string"
          ? artifact.metadata.bannerTitle
          : null,
    };
    artifactByCandidate.set(artifact.candidateId, current);
  }
  const uploads = new Map(
    uploadRows.map((upload) => [upload.candidateId, upload]),
  );

  const candidates = candidateRows.map((candidate): ReviewCandidate => {
    const candidateArtifacts = artifactByCandidate.get(candidate.id);
    const upload = uploads.get(candidate.id);
    return {
      id: candidate.id,
      ordinal: candidate.ordinal,
      startWordIndex: candidate.startWordIndex,
      endWordIndex: candidate.endWordIndex,
      startMs: candidate.startMs.toString(),
      endMs: candidate.endMs.toString(),
      transcriptExcerpt: candidate.transcriptExcerpt,
      selectionReason: candidate.selectionReason,
      hook: candidate.hook,
      topicalTags: candidate.topicalTags,
      provenance: candidate.provenance,
      boundaryMetadata: candidate.boundaryMetadata,
      reviewStatus: candidate.reviewStatus,
      reviewRevision: candidate.reviewRevision,
      publicationMetadata: candidate.publicationMetadata,
      publicationMetadataRevision: candidate.publicationMetadataRevision,
      publicationAuthorizedAt: candidate.publicationAuthorizedAt,
      preview: candidateArtifacts?.preview ?? null,
      final: candidateArtifacts?.final ?? null,
      uploadStatus: upload?.status ?? null,
      uploadError: upload?.error ?? null,
    };
  });
  const counts = countDecisions(candidates);
  return {
    ...run,
    ...counts,
    candidates,
    events: eventRows,
  };
}

export async function getSceneMetadataCandidate(candidateId: string) {
  const [candidate] = await database.db
    .select({
      id: clipCandidates.id,
      hook: clipCandidates.hook,
      transcriptExcerpt: clipCandidates.transcriptExcerpt,
      topicalTags: clipCandidates.topicalTags,
      publicationMetadata: clipCandidates.publicationMetadata,
      publicationMetadataRevision: clipCandidates.publicationMetadataRevision,
      reviewRevision: clipCandidates.reviewRevision,
      reviewStatus: clipCandidates.reviewStatus,
      runStatus: workflowRuns.status,
      sourcePath: sources.originalPath,
    })
    .from(clipCandidates)
    .innerJoin(workflowRuns, eq(workflowRuns.id, clipCandidates.workflowRunId))
    .innerJoin(sources, eq(sources.id, clipCandidates.sourceId))
    .where(eq(clipCandidates.id, candidateId))
    .limit(1);
  if (!candidate) throw new ReviewNotFoundError("Review candidate not found");
  return candidate;
}

export async function updateCandidateReview(
  candidateId: string,
  action: CandidateReviewAction,
  generatedForReviewRevision?: number,
): Promise<{
  reviewStatus: "pending" | "approved" | "rejected";
  reviewRevision: number;
  publicationMetadataRevision: number;
}> {
  if (
    action.action === "approve" &&
    !(await artifactMatchesChecksum(
      action.previewArtifactId,
      action.previewChecksum,
    ))
  ) {
    throw new ReviewConflictError(
      "The reviewed preview file no longer matches its durable checksum",
    );
  }
  return database.db.transaction(async (transaction) => {
    const [current] = await transaction
      .select({
        id: clipCandidates.id,
        runId: clipCandidates.workflowRunId,
        sourceId: clipCandidates.sourceId,
        reviewStatus: clipCandidates.reviewStatus,
        reviewRevision: clipCandidates.reviewRevision,
        metadataRevision: clipCandidates.publicationMetadataRevision,
        runStatus: workflowRuns.status,
        graphVersion: workflowRuns.graphVersion,
        currentNode: workflowRuns.currentNode,
      })
      .from(clipCandidates)
      .innerJoin(
        workflowRuns,
        eq(workflowRuns.id, clipCandidates.workflowRunId),
      )
      .where(eq(clipCandidates.id, candidateId))
      .for("update")
      .limit(1);
    if (!current) {
      throw new ReviewNotFoundError("Review candidate not found");
    }
    if (current.runStatus !== "waiting_for_review") {
      throw new ReviewConflictError(
        "Review decisions are locked after the review gate closes",
      );
    }
    if (
      current.graphVersion === "5.0.0" &&
      current.reviewStatus === "approved"
    ) {
      throw new ReviewConflictError(
        "This clip is already queued for publication and is locked.",
      );
    }

    if (
      generatedForReviewRevision !== undefined &&
      (current.reviewStatus !== "pending" ||
        current.reviewRevision !== generatedForReviewRevision)
    ) {
      throw new ReviewConflictError(
        "Review decision changed while generating the description",
      );
    }

    if (action.action === "save_metadata") {
      if (action.expectedMetadataRevision !== current.metadataRevision) {
        throw new ReviewConflictError(
          "Publication metadata changed; reload the review",
        );
      }
      const [updated] = await transaction
        .update(clipCandidates)
        .set({
          publicationMetadata: action.metadata,
          publicationMetadataRevision: sql`${clipCandidates.publicationMetadataRevision} + 1`,
          updatedAt: new Date(),
        })
        .where(eq(clipCandidates.id, candidateId))
        .returning({
          reviewStatus: clipCandidates.reviewStatus,
          reviewRevision: clipCandidates.reviewRevision,
          publicationMetadataRevision:
            clipCandidates.publicationMetadataRevision,
        });
      await appendReviewEvent(
        transaction,
        current,
        generatedForReviewRevision === undefined
          ? "publication_metadata_edited"
          : "publication_metadata_generated",
        {
          publicationMetadataRevision: updated!.publicationMetadataRevision,
        },
      );
      return updated!;
    }

    if (action.expectedReviewRevision !== current.reviewRevision) {
      throw new ReviewConflictError(
        "Review decision changed; reload the review",
      );
    }

    if (action.action === "approve") {
      if (action.expectedMetadataRevision !== current.metadataRevision) {
        throw new ReviewConflictError(
          "Publication metadata changed; reload the review",
        );
      }
      const [preview] = await transaction
        .select({ id: artifacts.id })
        .from(artifacts)
        .where(
          and(
            eq(artifacts.id, action.previewArtifactId),
            eq(artifacts.workflowRunId, current.runId),
            eq(artifacts.clipCandidateId, candidateId),
            eq(artifacts.artifactType, "preview_video"),
            eq(artifacts.checksum, action.previewChecksum),
            eq(artifacts.retained, true),
          ),
        )
        .limit(1)
        .for("update");
      if (!preview) {
        throw new ReviewConflictError(
          "The reviewed preview is no longer current",
        );
      }
      const [updated] = await transaction
        .update(clipCandidates)
        .set({
          reviewStatus: "approved",
          reviewRevision: sql`${clipCandidates.reviewRevision} + 1`,
          approvedPreviewArtifactId: action.previewArtifactId,
          approvedPreviewChecksum: action.previewChecksum,
          publicationAuthorizedAt: new Date(),
          publicationMetadata: action.metadata,
          publicationMetadataRevision: sql`${clipCandidates.publicationMetadataRevision} + 1`,
          updatedAt: new Date(),
        })
        .where(eq(clipCandidates.id, candidateId))
        .returning({
          reviewStatus: clipCandidates.reviewStatus,
          reviewRevision: clipCandidates.reviewRevision,
          publicationMetadataRevision:
            clipCandidates.publicationMetadataRevision,
        });
      await appendReviewEvent(transaction, current, "candidate_approved", {
        previewArtifactId: action.previewArtifactId,
        previewChecksum: action.previewChecksum,
        reviewRevision: updated!.reviewRevision,
        publicationMetadataRevision: updated!.publicationMetadataRevision,
        publicationAuthorized: true,
      });
      if (
        ["4.0.0", "5.0.0"].includes(current.graphVersion) &&
        current.currentNode === "finalizer"
      ) {
        // v5's review interrupt is compatible with v4 at this boundary. Preparing
        // and reviewing the source stays separate from each clip's media work.
        await transaction
          .update(workflowRuns)
          .set({ graphVersion: "5.0.0", updatedAt: new Date() })
          .where(eq(workflowRuns.id, current.runId));
        const approved = await transaction
          .select({
            id: clipCandidates.id,
            preview: clipCandidates.approvedPreviewArtifactId,
            checksum: clipCandidates.approvedPreviewChecksum,
            revision: clipCandidates.publicationMetadataRevision,
            authorizedAt: clipCandidates.publicationAuthorizedAt,
          })
          .from(clipCandidates)
          .where(
            and(
              eq(clipCandidates.workflowRunId, current.runId),
              eq(clipCandidates.reviewStatus, "approved"),
              current.graphVersion === "5.0.0"
                ? eq(clipCandidates.id, current.id)
                : undefined,
            ),
          );
        for (const clip of approved) {
          if (!clip.preview || !clip.checksum || !clip.authorizedAt) {
            throw new ReviewConflictError(
              "An approved clip has no valid publication authorization.",
            );
          }
          await transaction
            .insert(youtubeUploads)
            .values({
              workflowRunId: current.runId,
              clipCandidateId: clip.id,
              status: "awaiting_final_render",
              readyAt: clip.authorizedAt,
              createdAt: clip.authorizedAt,
              idempotencyKey: createHash("sha256")
                .update(
                  `${clip.id}:${clip.preview}:${clip.checksum}:${clip.revision}`,
                )
                .digest("hex"),
            })
            .onConflictDoNothing({ target: youtubeUploads.clipCandidateId });
        }
      }
      return updated!;
    }

    const [updated] = await transaction
      .update(clipCandidates)
      .set({
        reviewStatus: "rejected",
        reviewRevision: sql`${clipCandidates.reviewRevision} + 1`,
        approvedPreviewArtifactId: null,
        approvedPreviewChecksum: null,
        publicationAuthorizedAt: null,
        updatedAt: new Date(),
      })
      .where(eq(clipCandidates.id, candidateId))
      .returning({
        reviewStatus: clipCandidates.reviewStatus,
        reviewRevision: clipCandidates.reviewRevision,
        publicationMetadataRevision: clipCandidates.publicationMetadataRevision,
      });
    await appendReviewEvent(transaction, current, "candidate_rejected", {
      reviewRevision: updated!.reviewRevision,
    });
    return updated!;
  });
}

export async function rejectRemainingCandidates(
  runId: string,
  expectedRunStateRevision: number,
): Promise<number> {
  return database.db.transaction(async (transaction) => {
    const [run] = await transaction
      .select({
        id: workflowRuns.id,
        sourceId: workflowRuns.sourceId,
        status: workflowRuns.status,
        stateRevision: workflowRuns.stateRevision,
      })
      .from(workflowRuns)
      .where(eq(workflowRuns.id, runId))
      .for("update")
      .limit(1);
    if (!run) throw new ReviewNotFoundError("Review workflow not found");
    if (
      run.status !== "waiting_for_review" ||
      run.stateRevision !== expectedRunStateRevision
    ) {
      throw new ReviewConflictError(
        "Workflow review state changed; reload the review",
      );
    }
    const rejected = await transaction
      .update(clipCandidates)
      .set({
        reviewStatus: "rejected",
        reviewRevision: sql`${clipCandidates.reviewRevision} + 1`,
        approvedPreviewArtifactId: null,
        approvedPreviewChecksum: null,
        publicationAuthorizedAt: null,
        updatedAt: new Date(),
      })
      .where(
        and(
          eq(clipCandidates.workflowRunId, runId),
          eq(clipCandidates.reviewStatus, "pending"),
        ),
      )
      .returning({
        id: clipCandidates.id,
        reviewRevision: clipCandidates.reviewRevision,
      });
    if (rejected.length > 0) {
      await transaction.insert(workflowEvents).values(
        rejected.map((candidate) => ({
          workflowRunId: run.id,
          sourceId: run.sourceId,
          clipCandidateId: candidate.id,
          graphNode: "finalizer",
          eventType: "candidate_rejected",
          actor: "operator",
          payload: {
            reviewRevision: candidate.reviewRevision,
            rejectedBy: "reject_remaining",
          },
        })),
      );
    }
    return rejected.length;
  });
}

function countDecisions(candidates: ReviewCandidate[]) {
  return {
    candidateCount: candidates.length,
    pendingCount: candidates.filter((item) => item.reviewStatus === "pending")
      .length,
    approvedCount: candidates.filter((item) => item.reviewStatus === "approved")
      .length,
    rejectedCount: candidates.filter((item) => item.reviewStatus === "rejected")
      .length,
  };
}

async function appendReviewEvent(
  transaction: Parameters<Parameters<typeof database.db.transaction>[0]>[0],
  candidate: { id: string; runId: string; sourceId: string },
  eventType: string,
  payload: Record<string, unknown>,
) {
  await transaction.insert(workflowEvents).values({
    workflowRunId: candidate.runId,
    sourceId: candidate.sourceId,
    clipCandidateId: candidate.id,
    graphNode: "finalizer",
    eventType,
    actor: "operator",
    payload,
  });
}

export function publicationMetadataDefaults(
  candidate: Pick<
    ReviewCandidate,
    "hook" | "transcriptExcerpt" | "topicalTags" | "publicationMetadata"
  >,
): PublicationMetadata {
  const saved = candidate.publicationMetadata;
  return {
    title:
      typeof saved.title === "string" && saved.title.trim()
        ? saved.title.slice(0, 100)
        : candidate.hook.slice(0, 100),
    description:
      typeof saved.description === "string"
        ? saved.description.slice(0, 5_000)
        : candidate.transcriptExcerpt.slice(0, 5_000),
    tags: Array.isArray(saved.tags)
      ? saved.tags
          .filter((tag): tag is string => typeof tag === "string")
          .slice(0, 50)
      : candidate.topicalTags.slice(0, 50),
    categoryId:
      typeof saved.categoryId === "string" && /^\d+$/.test(saved.categoryId)
        ? saved.categoryId
        : "22",
    madeForKids:
      typeof saved.madeForKids === "boolean" ? saved.madeForKids : false,
    containsSyntheticMedia:
      typeof saved.containsSyntheticMedia === "boolean"
        ? saved.containsSyntheticMedia
        : false,
  };
}
