export type AnalyticsMetrics = {
  views: number;
  engagedViews: number;
  likes: number;
  comments: number;
  shares: number;
  estimatedMinutesWatched: number;
  averageViewDuration: number | null;
  averageViewPercentage: number | null;
  subscribersGained: number;
};

export type AnalyticsSnapshotRecord = {
  retrievedAt: Date;
  metrics: AnalyticsMetrics;
};

export type AnalyticsClipRecord = {
  uploadId: string;
  videoId: string;
  runId: string;
  sourcePath: string;
  title: string;
  hook: string;
  selectionReason: string;
  topicalTags: string[];
  framingMode: string;
  publishedAt: Date | null;
  snapshots: AnalyticsSnapshotRecord[];
};

export function normalizeAnalyticsMetrics(
  values: Record<string, number | null>,
): AnalyticsMetrics {
  return {
    views: count(values.views),
    engagedViews: count(values.engagedViews),
    likes: count(values.likes),
    comments: count(values.comments),
    shares: count(values.shares),
    estimatedMinutesWatched: number(values.estimatedMinutesWatched) ?? 0,
    averageViewDuration: number(values.averageViewDuration),
    averageViewPercentage: number(values.averageViewPercentage),
    subscribersGained: count(values.subscribersGained),
  };
}

export function latestAnalytics(
  clip: AnalyticsClipRecord,
): AnalyticsSnapshotRecord | undefined {
  return clip.snapshots.at(-1);
}

export function previousAnalytics(
  clip: AnalyticsClipRecord,
): AnalyticsSnapshotRecord | undefined {
  return clip.snapshots.at(-2);
}

export function summarizeAnalytics(clips: AnalyticsClipRecord[]) {
  const syncTimes = [
    ...new Set(
      clips.flatMap((clip) =>
        clip.snapshots.map((snapshot) => snapshot.retrievedAt.getTime()),
      ),
    ),
  ].sort((left, right) => left - right);
  const previousSyncTime = syncTimes.at(-2);
  let totalViews = 0;
  let viewDelta = 0;
  let totalWatchMinutes = 0;
  let totalEngagements = 0;
  let weightedPercentage = 0;
  let percentageWeight = 0;
  let lastRetrievedAt: Date | null = null;
  let trackedClips = 0;
  let historicalClips = 0;

  for (const clip of clips) {
    const latest = latestAnalytics(clip);
    if (!latest) continue;
    trackedClips += 1;
    totalViews += latest.metrics.views;
    if (previousSyncTime !== undefined) {
      const previous = clip.snapshots.find(
        (snapshot) => snapshot.retrievedAt.getTime() === previousSyncTime,
      );
      historicalClips += 1;
      viewDelta += latest.metrics.views - (previous?.metrics.views ?? 0);
    }
    totalWatchMinutes += latest.metrics.estimatedMinutesWatched;
    totalEngagements +=
      latest.metrics.likes + latest.metrics.comments + latest.metrics.shares;
    if (latest.metrics.averageViewPercentage !== null) {
      const weight = Math.max(
        latest.metrics.engagedViews,
        latest.metrics.views,
        1,
      );
      weightedPercentage += latest.metrics.averageViewPercentage * weight;
      percentageWeight += weight;
    }
    if (!lastRetrievedAt || latest.retrievedAt > lastRetrievedAt) {
      lastRetrievedAt = latest.retrievedAt;
    }
  }

  return {
    trackedClips,
    historicalClips,
    totalViews,
    viewDelta,
    totalWatchMinutes,
    totalEngagements,
    averageViewPercentage:
      percentageWeight > 0 ? weightedPercentage / percentageWeight : null,
    lastRetrievedAt,
  };
}

function number(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function count(value: number | null | undefined): number {
  return Math.max(0, Math.trunc(number(value) ?? 0));
}
