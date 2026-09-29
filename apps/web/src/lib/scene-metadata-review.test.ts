import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => {
  const chain: Record<string, ReturnType<typeof vi.fn>> = {};
  for (const method of ["from", "innerJoin", "where", "for"])
    chain[method] = vi.fn(() => chain);
  chain.limit = vi.fn();
  const transaction = { select: vi.fn(() => chain), update: vi.fn() };
  return {
    chain,
    transaction,
    database: {
      db: {
        transaction: async (callback: (tx: typeof transaction) => unknown) =>
          callback(transaction),
      },
    },
  };
});
vi.mock("server-only", () => ({}));
vi.mock("./artifact-files", () => ({ artifactMatchesChecksum: vi.fn() }));
vi.mock("./database", () => ({ database: mocks.database }));
import {
  updateCandidateReview,
  ReviewConflictError,
} from "./review-repository";

beforeEach(() => vi.clearAllMocks());
it.each([
  {
    reviewStatus: "rejected",
    reviewRevision: 2,
    metadataRevision: 1,
    runStatus: "waiting_for_review",
  },
  {
    reviewStatus: "pending",
    reviewRevision: 3,
    metadataRevision: 1,
    runStatus: "waiting_for_review",
  },
  {
    reviewStatus: "pending",
    reviewRevision: 1,
    metadataRevision: 2,
    runStatus: "waiting_for_review",
  },
  {
    reviewStatus: "pending",
    reviewRevision: 1,
    metadataRevision: 1,
    runStatus: "runnable",
  },
])(
  "checks current state under the transaction lock before writing generated text: %s",
  async (current) => {
    mocks.chain.limit!.mockResolvedValue([current]);
    await expect(
      updateCandidateReview(
        "candidate",
        {
          action: "save_metadata",
          expectedMetadataRevision: 1,
          metadata: {
            title: "Generated title",
            description: "Generated description",
            tags: [],
            categoryId: "24",
            madeForKids: false,
            containsSyntheticMedia: false,
          },
        },
        1,
      ),
    ).rejects.toBeInstanceOf(ReviewConflictError);
    expect(mocks.chain.for).toHaveBeenCalledWith("update");
    expect(mocks.transaction.update).not.toHaveBeenCalled();
  },
);
