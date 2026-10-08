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
  PublicationRetryButton: () => null,
}));
vi.mock("@/components/publication-skip-button", () => ({
  PublicationSkipButton: () => null,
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
