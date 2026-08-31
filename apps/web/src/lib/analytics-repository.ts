import "server-only";

import {
  analyticsSnapshots,
  clipCandidates,
  sources,
  workflowRuns,
  youtubeUploads,
} from "@greenlight/database";
import { and, asc, desc, eq, isNotNull } from "drizzle-orm";

import {
  normalizeAnalyticsMetrics,
  type AnalyticsClipRecord,
} from "./analytics-metrics";
import { database } from "./database";

export async function listAnalyticsClips(): Promise<AnalyticsClipRecord[]> {
  const rows = await database.db
    .select({
      uploadId: youtubeUploads.id,
      videoId: youtubeUploads.youtubeVideoId,
      runId: workflowRuns.id,
      sourcePath: sources.originalPath,
      metadata: clipCandidates.publicationMetadata,
      hook: clipCandidates.hook,
      selectionReason: clipCandidates.selectionReason,
      topicalTags: clipCandidates.topicalTags,
      renderConfiguration: clipCandidates.renderConfiguration,
      publishedAt: youtubeUploads.publishedAt,
      retrievedAt: analyticsSnapshots.retrievedAt,
      metrics: analyticsSnapshots.metrics,
    })
    .from(youtubeUploads)
    .innerJoin(
      clipCandidates,
      eq(clipCandidates.id, youtubeUploads.clipCandidateId),
    )
    .innerJoin(workflowRuns, eq(workflowRuns.id, youtubeUploads.workflowRunId))
    .innerJoin(sources, eq(sources.id, workflowRuns.sourceId))
    .leftJoin(
      analyticsSnapshots,
      eq(analyticsSnapshots.youtubeUploadId, youtubeUploads.id),
    )
    .where(
      and(
        eq(youtubeUploads.status, "published"),
        isNotNull(youtubeUploads.youtubeVideoId),
      ),
    )
    .orderBy(
      desc(youtubeUploads.publishedAt),
      asc(analyticsSnapshots.retrievedAt),
    );

  const clips = new Map<string, AnalyticsClipRecord>();
  for (const row of rows) {
    if (!row.videoId) continue;
    let clip = clips.get(row.uploadId);
    if (!clip) {
      const framingMode = row.renderConfiguration.framingMode;
      clip = {
        uploadId: row.uploadId,
        videoId: row.videoId,
        runId: row.runId,
        sourcePath: row.sourcePath,
        title:
          typeof row.metadata.title === "string" && row.metadata.title.trim()
            ? row.metadata.title
            : row.hook,
        hook: row.hook,
        selectionReason: row.selectionReason,
        topicalTags: row.topicalTags,
        framingMode:
          typeof framingMode === "string" ? framingMode : "center_crop",
        publishedAt: row.publishedAt,
        snapshots: [],
      };
      clips.set(row.uploadId, clip);
    }
    if (row.retrievedAt && row.metrics) {
      clip.snapshots.push({
        retrievedAt: row.retrievedAt,
        metrics: normalizeAnalyticsMetrics(row.metrics),
      });
    }
  }
  return [...clips.values()];
}
