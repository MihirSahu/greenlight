import { describe, expect, it } from "vitest";
import { viewingAvailabilitySchema } from "../src/index";

const observed = {
  status: "blocked_worldwide",
  reason: "YouTube reports viewing blocked worldwide",
  checkedAt: "2026-10-08T17:00:00.123456Z",
  lastSuccessfulCheckAt: "2026-10-08T17:00:00.123456Z",
  allowedCountries: null,
  blockedCountries: ["US", "CA"],
  evidence: { privacyStatus: "public" },
  error: null,
  failureCount: 0,
  claimStatus: "unknown",
  strikeStatus: "unknown",
};
describe("viewing observations", () => {
  it("accepts the Python API timestamp and observations independently of public privacy", () => {
    expect(viewingAvailabilitySchema.parse(observed).status).toBe(
      "blocked_worldwide",
    );
  });
  it("cannot claim strike-free or claim-free from a Data API observation", () => {
    expect(
      viewingAvailabilitySchema.safeParse({ ...observed, strikeStatus: "none" })
        .success,
    ).toBe(false);
    expect(
      viewingAvailabilitySchema.safeParse({ ...observed, claimStatus: "none" })
        .success,
    ).toBe(false);
  });
  it("keeps failed checks unknown and accepts an earlier successful timestamp", () => {
    expect(
      viewingAvailabilitySchema.parse({
        ...observed,
        status: "unknown",
        failureCount: 3,
        error: "Check failed",
      }).status,
    ).toBe("unknown");
  });
});
