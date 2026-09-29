import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  read: vi.fn(),
  update: vi.fn(),
  generate: vi.fn(),
}));
vi.mock("@/lib/request-validation", () => ({
  hasJsonContentType: (request: Request) =>
    request.headers.get("content-type") === "application/json",
}));
vi.mock("@/lib/review-repository", () => ({
  getSceneMetadataCandidate: mocks.read,
  updateCandidateReview: mocks.update,
  ReviewConflictError: class extends Error {},
  ReviewNotFoundError: class extends Error {},
  publicationMetadataDefaults: () => ({
    title: "Old quote",
    description: "Subtitles",
    tags: ["video"],
    categoryId: "24",
    madeForKids: false,
    containsSyntheticMedia: false,
  }),
}));
vi.mock("@/lib/workflow-client", () => ({
  generateSceneMetadata: mocks.generate,
  WorkflowServiceError: class extends Error {
    status = 503;
  },
}));
vi.mock(
  "@/lib/scene-metadata",
  async () => import("../../../../../lib/scene-metadata"),
);

import { POST } from "./route";
import { ReviewConflictError } from "@/lib/review-repository";

const id = "7aad1e7e-d0a0-44fb-b1fd-bd6510556777";
const candidate = {
  runStatus: "waiting_for_review",
  reviewStatus: "pending",
  publicationMetadata: {},
  publicationMetadataRevision: 1,
  reviewRevision: 1,
  sourcePath: "Product.Demo.Day.2026.1080p.mp4",
  transcriptExcerpt: "Now open the queue.",
};
function send() {
  return POST(
    new Request("http://localhost/api/candidates/metadata", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        expectedMetadataRevision: 1,
        expectedReviewRevision: 1,
      }),
    }),
    { params: Promise.resolve({ candidateId: id }) },
  );
}
beforeEach(() => {
  vi.resetAllMocks();
  mocks.read.mockResolvedValue(candidate);
  mocks.generate.mockResolvedValue({
    title: "The speaker answers audience questions",
    description: "The speaker walks through a live demo.",
  });
  mocks.update.mockResolvedValue({
    reviewStatus: "pending",
    reviewRevision: 1,
    publicationMetadataRevision: 2,
  });
});
it("uses stored subtitles and saves generated text without approving", async () => {
  const response = await send();
  expect(response.status).toBe(200);
  expect(mocks.generate).toHaveBeenCalledWith(
    "Product Demo Day (2026)",
    "Now open the queue.",
  );
  expect(mocks.update).toHaveBeenCalledWith(
    id,
    expect.objectContaining({
      action: "save_metadata",
      expectedMetadataRevision: 1,
      metadata: expect.objectContaining({
        title: "The speaker answers audience questions",
        tags: ["video"],
      }),
    }),
    1,
  );
  expect((await response.json()).publicationMetadataRevision).toBe(2);
});
it.each([
  { publicationMetadata: { title: "Handwritten" } },
  { reviewStatus: "approved" },
  { publicationMetadataRevision: 2 },
  { reviewRevision: 2 },
  { runStatus: "completed" },
])("does not generate for stale or saved reviews: %s", async (changes) => {
  mocks.read.mockResolvedValue({ ...candidate, ...changes });
  expect((await send()).status).toBe(409);
  expect(mocks.generate).not.toHaveBeenCalled();
  expect(mocks.update).not.toHaveBeenCalled();
});
it("reports a conflict if an edit or decision arrived during generation", async () => {
  mocks.update.mockRejectedValue(new ReviewConflictError("Review changed"));
  expect((await send()).status).toBe(409);
});
it("leaves metadata untouched when generation fails", async () => {
  mocks.generate.mockRejectedValue(new Error("provider unavailable"));
  expect((await send()).status).toBe(503);
  expect(mocks.update).not.toHaveBeenCalled();
});
