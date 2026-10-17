import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterAll, beforeAll, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => {
  const chain: Record<string, ReturnType<typeof vi.fn>> = {};
  chain.from = vi.fn(() => chain);
  chain.innerJoin = vi.fn(() => chain);
  chain.orderBy = vi.fn();
  return { chain, database: { db: { select: vi.fn(() => chain) } } };
});

vi.mock("server-only", () => ({}));
vi.mock("../../lib/database", () => ({ database: mocks.database }));
vi.mock(
  "@/lib/publication-repository",
  () => import("../../lib/publication-repository"),
);
vi.mock(
  "@/components/dashboard-primitives",
  () => import("../../components/dashboard-primitives"),
);
vi.mock("@/components/ui/button", () => import("../../components/ui/button"));
vi.mock("@/lib/utils", () => import("../../lib/utils"));
vi.mock("@/lib/workflow-client", () => ({
  getYouTubeConnection: async () => null,
}));
vi.mock("@/components/publication-availability", () => ({
  PublicationAvailability: () => null,
  PublicationAutoRefresh: () => null,
}));
vi.mock("@/components/publication-retry-button", () => ({
  PublicationRetryButton: ({ uploadId }: { uploadId?: string }) =>
    React.createElement("button", { "data-upload-id": uploadId }, "Retry"),
}));
vi.mock("@/components/publication-skip-button", () => ({
  PublicationSkipButton: () => React.createElement("button", null, "Skip clip"),
}));

import PublicationsPage from "./page";

beforeAll(() => vi.stubGlobal("React", React));
afterAll(() => vi.unstubAllGlobals());

it.each([
  ["clips_deleted", null, false],
  ["clips_deleted", "published-video", false],
  ["finalizer", null, true],
])(
  "preserves publication history and only links to available reviews (%s, %s)",
  async (currentNode, youtubeVideoId, hasReviewLink) => {
    mocks.chain.orderBy.mockResolvedValue([
      {
        id: "upload-1",
        runId: "run-1",
        sourcePath: "video.mp4",
        hook: "Original hook",
        metadata: { title: "Saved publication title" },
        viewingAvailability: {},
        status: youtubeVideoId ? "published" : "skipped",
        runStatus: "completed",
        currentNode,
        requiredAction: null,
        youtubeVideoId,
        updatedAt: new Date("2026-10-08T17:00:00Z"),
        publishedAt: null,
      },
    ]);
    const html = renderToStaticMarkup(
      await PublicationsPage({ searchParams: Promise.resolve({}) }),
    );
    expect(html).toContain("Saved publication title");
    expect(html.includes('href="/reviews/run-1"')).toBe(hasReviewLink);
    if (youtubeVideoId) {
      expect(html).toContain("https://www.youtube.com/watch?v=published-video");
    } else if (!hasReviewLink) {
      expect(html).toContain("Local clips deleted");
    }
  },
);

it.each(["waiting_for_review", "completed"])(
  "keeps individual publication recovery available while the source is %s",
  async (runStatus) => {
    mocks.chain.orderBy.mockResolvedValue([
      {
        id: "upload-individual",
        runId: "run-individual",
        sourcePath: "video.mp4",
        hook: "Clip",
        metadata: { title: "Clip" },
        viewingAvailability: {},
        status: "user_action_required",
        runStatus,
        graphVersion: "5.0.0",
        currentNode: "finalizer",
        requiredAction: null,
        error: "Reconnect YouTube",
        youtubeVideoId: null,
        updatedAt: new Date("2026-10-15T17:00:00Z"),
        publishedAt: null,
      },
    ]);
    const html = renderToStaticMarkup(
      await PublicationsPage({ searchParams: Promise.resolve({}) }),
    );
    expect(html).toContain('data-upload-id="upload-individual"');
    expect(html).toContain(">Retry</button>");
    expect(html).toContain(">Skip clip</button>");
    expect(html).toContain("Reconnect YouTube");
    expect(html).not.toContain("Retry queued");
  },
);

it.each(["runnable", "running", "retryable", "user_action_required"])(
  "shows pending progress or restored controls as the retry changes state (%s)",
  async (runStatus) => {
    mocks.chain.orderBy.mockResolvedValue([
      {
        id: "upload-1",
        runId: "run-1",
        sourcePath: "video.mp4",
        hook: "Clip",
        metadata: { title: "Clip" },
        viewingAvailability: {},
        status: "user_action_required",
        runStatus,
        currentNode: "publisher",
        requiredAction: runStatus === "user_action_required" ? "retry" : null,
        error: "invalid_grant",
        youtubeVideoId: null,
        updatedAt: new Date("2026-10-15T17:00:00Z"),
        publishedAt: null,
      },
    ]);
    const html = renderToStaticMarkup(
      await PublicationsPage({ searchParams: Promise.resolve({}) }),
    );
    if (runStatus === "user_action_required") {
      expect(html).toContain("invalid_grant");
      expect(html).toContain(">Retry</button>");
      expect(html).toContain(">Skip clip</button>");
      expect(html).not.toContain("Retry queued");
    } else {
      expect(html).toContain("Retry queued");
      expect(html).not.toContain("invalid_grant");
      expect(html).not.toContain(">Retry</button>");
      expect(html).not.toContain(">Skip clip</button>");
    }
  },
);
