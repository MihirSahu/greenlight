import "server-only";
import {
  viewingAvailabilitySchema,
  type ViewingAvailability,
} from "@greenlight/contracts";

import {
  clipCandidates,
  sources,
  workflowRuns,
  youtubeUploads,
} from "@greenlight/database";
import { desc, eq } from "drizzle-orm";

import { database } from "./database";

export type PublicationRecord = {
  id: string;
  candidateId: string;
  runId: string;
  sourceId: string;
  sourcePath: string;
  title: string;
  availability: ViewingAvailability | null;
  status: string;
  runStatus: string;
  individualPublication: boolean;
  reviewAvailable: boolean;
  requiredAction: string | null;
  youtubeVideoId: string | null;
  publishedAt: Date | null;
  readyAt: Date | null;
  error: string | null;
  createdAt: Date;
  updatedAt: Date;
};

export async function listPublications(): Promise<PublicationRecord[]> {
  const rows = await database.db
    .select({
      id: youtubeUploads.id,
      candidateId: youtubeUploads.clipCandidateId,
      runId: workflowRuns.id,
      sourceId: sources.id,
      sourcePath: sources.originalPath,
      hook: clipCandidates.hook,
      metadata: clipCandidates.publicationMetadata,
      viewingAvailability: youtubeUploads.viewingAvailability,
      status: youtubeUploads.status,
      runStatus: workflowRuns.status,
      graphVersion: workflowRuns.graphVersion,
      currentNode: workflowRuns.currentNode,
      requiredAction: workflowRuns.requiredAction,
      youtubeVideoId: youtubeUploads.youtubeVideoId,
      publishedAt: youtubeUploads.publishedAt,
      readyAt: youtubeUploads.readyAt,
      error: youtubeUploads.error,
      createdAt: youtubeUploads.createdAt,
      updatedAt: youtubeUploads.updatedAt,
    })
    .from(youtubeUploads)
    .innerJoin(
      clipCandidates,
      eq(clipCandidates.id, youtubeUploads.clipCandidateId),
    )
    .innerJoin(workflowRuns, eq(workflowRuns.id, youtubeUploads.workflowRunId))
    .innerJoin(sources, eq(sources.id, workflowRuns.sourceId))
    .orderBy(desc(youtubeUploads.createdAt));

  return rows.map(
    ({
      hook,
      metadata,
      viewingAvailability,
      currentNode,
      graphVersion,
      ...row
    }) => ({
      individualPublication: graphVersion === "5.0.0",
      reviewAvailable: currentNode !== "clips_deleted",
      availability:
        viewingAvailabilitySchema.safeParse(viewingAvailability).data ?? null,
      ...row,
      title:
        typeof metadata.title === "string" && metadata.title.trim()
          ? metadata.title
          : hook,
    }),
  );
}
