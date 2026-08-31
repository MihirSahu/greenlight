import { getTableName } from "drizzle-orm";
import { describe, expect, it } from "vitest";

import {
  analyticsSnapshots,
  artifacts,
  clipCandidates,
  configurationSnapshots,
  settings,
  sources,
  transcripts,
  workflowEvents,
  workflowControls,
  workflowOperationClaims,
  workflowRuns,
  youtubeOauthCredentials,
  youtubeUploads,
} from "../src/schema";

describe("domain schema ownership", () => {
  it("exports every Phase 1 domain table", () => {
    expect(
      [
        sources,
        configurationSnapshots,
        transcripts,
        clipCandidates,
        artifacts,
        workflowRuns,
        workflowControls,
        workflowOperationClaims,
        workflowEvents,
        youtubeUploads,
        youtubeOauthCredentials,
        analyticsSnapshots,
        settings,
      ].map(getTableName),
    ).toEqual([
      "sources",
      "configuration_snapshots",
      "transcripts",
      "clip_candidates",
      "artifacts",
      "workflow_runs",
      "workflow_controls",
      "workflow_operation_claims",
      "workflow_events",
      "youtube_uploads",
      "youtube_oauth_credentials",
      "analytics_snapshots",
      "settings",
    ]);
  });
});
