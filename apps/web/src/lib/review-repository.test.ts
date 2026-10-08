import { beforeEach, describe, expect, it, vi } from "vitest";
import { PgDialect } from "drizzle-orm/pg-core";

const mocks = vi.hoisted(() => {
  const zeroCandidateRun = {
    id: "3d957824-98a8-495f-8a4f-399e9d847973",
    sourceId: "fd27cd37-5caf-4b54-8091-2cd2672c6d32",
    sourcePath: "talk.mp4",
    status: "waiting_for_review",
    currentNode: "finalizer",
    stateRevision: 4,
    requestedAt: new Date("2026-08-30T12:00:00Z"),
    candidateCount: 0,
    pendingCount: 0,
    approvedCount: 0,
    rejectedCount: 0,
  };
  const chain: Record<string, ReturnType<typeof vi.fn>> = {};
  chain.from = vi.fn(() => chain);
  chain.innerJoin = vi.fn(() => chain);
  chain.leftJoin = vi.fn(() => chain);
  chain.where = vi.fn(() => chain);
  chain.groupBy = vi.fn(() => chain);
  chain.orderBy = vi.fn(async () => [zeroCandidateRun]);
  return {
    chain,
    database: { db: { select: vi.fn(() => chain) } },
    zeroCandidateRun,
  };
});

vi.mock("server-only", () => ({}));
vi.mock("./artifact-files", () => ({
  artifactMatchesChecksum: vi.fn(),
}));
vi.mock("./database", () => ({ database: mocks.database }));

import { listReviewRuns } from "./review-repository";

describe("review run listing", () => {
  beforeEach(() => vi.clearAllMocks());

  it("retains workflows that have no candidates", async () => {
    await expect(listReviewRuns()).resolves.toEqual([mocks.zeroCandidateRun]);
    expect(mocks.chain.leftJoin).toHaveBeenCalledOnce();
    const filter = new PgDialect().sqlToQuery(
      mocks.chain.where.mock.calls[0][0],
    );
    expect(filter.sql).toContain(
      '"workflow_runs"."current_node" IS DISTINCT FROM \'clips_deleted\'',
    );
  });
});
