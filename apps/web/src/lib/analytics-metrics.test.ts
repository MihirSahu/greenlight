import { describe, expect, it } from "vitest";

import {
  normalizeAnalyticsMetrics,
  summarizeAnalytics,
  type AnalyticsClipRecord,
} from "./analytics-metrics";

describe("analytics metrics", () => {
  it("summarizes latest snapshots and preserves historical deltas", () => {
    const clip: AnalyticsClipRecord = {
      uploadId: "upload-1",
      videoId: "video-1",
      runId: "run-1",
      sourcePath: "talk.mp4",
      title: "Clip",
      hook: "Hook",
      selectionReason: "Reason",
      topicalTags: ["topic"],
      framingMode: "center_crop",
      publishedAt: new Date("2026-08-29T12:00:00Z"),
      snapshots: [
        {
          retrievedAt: new Date("2026-08-30T12:00:00Z"),
          metrics: normalizeAnalyticsMetrics({ views: 40 }),
        },
        {
          retrievedAt: new Date("2026-08-31T12:00:00Z"),
          metrics: normalizeAnalyticsMetrics({
            views: 100,
            engagedViews: 80,
            likes: 12,
            comments: 3,
            shares: 2,
            estimatedMinutesWatched: 50,
            averageViewPercentage: 75,
          }),
        },
      ],
    };

    expect(summarizeAnalytics([clip])).toMatchObject({
      trackedClips: 1,
      historicalClips: 1,
      totalViews: 100,
      viewDelta: 60,
      totalWatchMinutes: 50,
      totalEngagements: 17,
      averageViewPercentage: 75,
    });
  });

  it("does not present a first snapshot as a historical gain", () => {
    const clip: AnalyticsClipRecord = {
      uploadId: "upload-1",
      videoId: "video-1",
      runId: "run-1",
      sourcePath: "talk.mp4",
      title: "Clip",
      hook: "Hook",
      selectionReason: "Reason",
      topicalTags: [],
      framingMode: "center_crop",
      publishedAt: new Date("2026-08-29T12:00:00Z"),
      snapshots: [
        {
          retrievedAt: new Date("2026-08-31T12:00:00Z"),
          metrics: normalizeAnalyticsMetrics({ views: 100 }),
        },
      ],
    };

    expect(summarizeAnalytics([clip])).toMatchObject({
      trackedClips: 1,
      historicalClips: 0,
      totalViews: 100,
      viewDelta: 0,
    });
  });

  it("includes newly tracked clips in the change since the previous sync", () => {
    const previousSync = new Date("2026-08-30T12:00:00Z");
    const currentSync = new Date("2026-08-31T12:00:00Z");
    const established: AnalyticsClipRecord = {
      uploadId: "upload-1",
      videoId: "video-1",
      runId: "run-1",
      sourcePath: "talk.mp4",
      title: "Established clip",
      hook: "Hook",
      selectionReason: "Reason",
      topicalTags: [],
      framingMode: "center_crop",
      publishedAt: previousSync,
      snapshots: [
        {
          retrievedAt: previousSync,
          metrics: normalizeAnalyticsMetrics({ views: 40 }),
        },
        {
          retrievedAt: currentSync,
          metrics: normalizeAnalyticsMetrics({ views: 50 }),
        },
      ],
    };
    const newClip: AnalyticsClipRecord = {
      ...established,
      uploadId: "upload-2",
      videoId: "video-2",
      title: "New clip",
      snapshots: [
        {
          retrievedAt: currentSync,
          metrics: normalizeAnalyticsMetrics({ views: 25 }),
        },
      ],
    };

    expect(summarizeAnalytics([established, newClip])).toMatchObject({
      historicalClips: 2,
      totalViews: 75,
      viewDelta: 35,
    });
  });
});
