import { beforeEach, expect, it, vi } from "vitest";
import { getTableName } from "drizzle-orm";

const mocks = vi.hoisted(() => ({
  checksum: vi.fn(),
  transaction: vi.fn(),
  current: {
    id: "clip-a",
    runId: "run-a",
    sourceId: "source-a",
    reviewStatus: "pending",
    reviewRevision: 1,
    metadataRevision: 1,
    runStatus: "waiting_for_review",
    graphVersion: "4.0.0",
    currentNode: "finalizer",
  },
}));
vi.mock("server-only", () => ({}));
vi.mock("./artifact-files", () => ({
  artifactMatchesChecksum: mocks.checksum,
}));
vi.mock("./database", () => ({
  database: { db: { transaction: mocks.transaction } },
}));
import { updateCandidateReview } from "./review-repository";

const queued: Record<string, unknown>[] = [];
const updates: Record<string, unknown>[] = [];
const approval = {
  action: "approve" as const,
  expectedReviewRevision: 1,
  expectedMetadataRevision: 1,
  previewArtifactId: "11111111-1111-4111-8111-111111111111",
  previewChecksum: "a".repeat(64),
  metadata: {
    title: "Clip",
    description: "Description",
    tags: ["test"],
    categoryId: "22",
    madeForKids: false,
    containsSyntheticMedia: false,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  queued.length = 0;
  updates.length = 0;
  mocks.current.reviewStatus = "pending";
  mocks.current.runStatus = "waiting_for_review";
  mocks.current.graphVersion = "4.0.0";
  mocks.checksum.mockResolvedValue(true);
  mocks.transaction.mockImplementation(async (body) => {
    let selects = 0;
    const rows = [
      [mocks.current],
      [{ id: approval.previewArtifactId }],
      [
        {
          id: "earlier-approved",
          preview: approval.previewArtifactId,
          checksum: approval.previewChecksum,
          revision: 2,
          authorizedAt: new Date("2026-10-15T16:00:00Z"),
        },
        {
          id: "clip-a",
          preview: approval.previewArtifactId,
          checksum: approval.previewChecksum,
          revision: 2,
          authorizedAt: new Date("2026-10-15T17:00:00Z"),
        },
      ],
    ];
    return body({
      select: () => {
        const result = rows[selects++];
        const chain: Record<string, unknown> = {};
        for (const name of ["from", "innerJoin", "where", "for"])
          chain[name] = () => chain;
        chain.limit = () => chain;
        chain.then = (resolve: (value: unknown) => unknown) =>
          Promise.resolve(result).then(resolve);
        return chain;
      },
      update: () => ({
        set: (values: Record<string, unknown>) => {
          updates.push(values);
          return {
            where: () => ({
              returning: async () => [
                {
                  reviewStatus: "approved",
                  reviewRevision: 2,
                  publicationMetadataRevision: 2,
                },
              ],
            }),
          };
        },
      }),
      insert: (table: Parameters<typeof getTableName>[0]) => ({
        values: (values: Record<string, unknown>) => ({
          onConflictDoNothing: async () => {
            if (getTableName(table) === "youtube_uploads") queued.push(values);
          },
        }),
      }),
    });
  });
});

it("queues approved clips immediately while leaving the source review open", async () => {
  await updateCandidateReview("clip-a", approval);
  expect(queued.map((clip) => clip.clipCandidateId)).toEqual([
    "earlier-approved",
    "clip-a",
  ]);
  expect(queued.every((clip) => clip.status === "awaiting_final_render")).toBe(
    true,
  );
  expect(queued[0].createdAt).toEqual(new Date("2026-10-15T16:00:00Z"));
  expect(queued[0].idempotencyKey).toMatch(/^[a-f0-9]{64}$/);
  expect(updates).toContainEqual(
    expect.objectContaining({ graphVersion: "5.0.0" }),
  );
  expect(updates.some((update) => "status" in update)).toBe(false);
});

it("locks a queued clip against approval or metadata changes", async () => {
  mocks.current.graphVersion = "5.0.0";
  mocks.current.reviewStatus = "approved";
  await expect(updateCandidateReview("clip-a", approval)).rejects.toThrow(
    "already queued",
  );
  expect(queued).toEqual([]);
});

it("never queues an unverified preview or a stale review", async () => {
  mocks.checksum.mockResolvedValue(false);
  await expect(updateCandidateReview("clip-a", approval)).rejects.toThrow(
    "checksum",
  );
  expect(mocks.transaction).not.toHaveBeenCalled();
  mocks.checksum.mockResolvedValue(true);
  await expect(
    updateCandidateReview("clip-a", { ...approval, expectedReviewRevision: 0 }),
  ).rejects.toThrow("Review decision changed");
  expect(queued).toEqual([]);
});
