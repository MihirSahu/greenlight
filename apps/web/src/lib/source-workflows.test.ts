import { describe, expect, it } from "vitest";

import { canStartSource } from "./source-workflows";

describe("source workflow controls", () => {
  it("allows terminal sources to start another immutable run", () => {
    expect(canStartSource({ activeRunStatus: null })).toBe(true);
  });

  it("prevents another start while any run is active", () => {
    for (const activeRunStatus of [
      "runnable",
      "running",
      "waiting_for_review",
      "retryable",
      "user_action_required",
      "paused",
    ] as const) {
      expect(canStartSource({ activeRunStatus })).toBe(false);
    }
  });
});
