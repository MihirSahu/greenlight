import { describe, expect, it, vi } from "vitest";

import { shouldSelectReviewCandidate } from "./review-draft";

describe("review candidate selection", () => {
  it("switches directly when the current candidate is clean", () => {
    const confirmDiscard = vi.fn(() => false);

    expect(
      shouldSelectReviewCandidate({
        currentId: "candidate-1",
        busyCandidateId: undefined,
        dirtyCandidateId: undefined,
        nextId: "candidate-2",
        confirmDiscard,
      }),
    ).toBe(true);
    expect(confirmDiscard).not.toHaveBeenCalled();
  });

  it("keeps a candidate selected when discarding changes is declined", () => {
    expect(
      shouldSelectReviewCandidate({
        currentId: "candidate-1",
        busyCandidateId: undefined,
        dirtyCandidateId: "candidate-1",
        nextId: "candidate-2",
        confirmDiscard: () => false,
      }),
    ).toBe(false);
  });

  it("switches after the reviewer confirms discarding changes", () => {
    expect(
      shouldSelectReviewCandidate({
        currentId: "candidate-1",
        busyCandidateId: undefined,
        dirtyCandidateId: "candidate-1",
        nextId: "candidate-2",
        confirmDiscard: () => true,
      }),
    ).toBe(true);
  });

  it("does not prompt when the selected candidate is clicked again", () => {
    const confirmDiscard = vi.fn(() => true);

    expect(
      shouldSelectReviewCandidate({
        currentId: "candidate-1",
        busyCandidateId: undefined,
        dirtyCandidateId: "candidate-1",
        nextId: "candidate-1",
        confirmDiscard,
      }),
    ).toBe(false);
    expect(confirmDiscard).not.toHaveBeenCalled();
  });

  it("keeps the active candidate visible while its mutation is pending", () => {
    const confirmDiscard = vi.fn(() => true);

    expect(
      shouldSelectReviewCandidate({
        currentId: "candidate-1",
        busyCandidateId: "candidate-1",
        dirtyCandidateId: "candidate-1",
        nextId: "candidate-2",
        confirmDiscard,
      }),
    ).toBe(false);
    expect(confirmDiscard).not.toHaveBeenCalled();
  });
});
