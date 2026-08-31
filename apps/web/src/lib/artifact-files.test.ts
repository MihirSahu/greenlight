import { describe, expect, it } from "vitest";

import { parseByteRange } from "./byte-range";

describe("artifact byte ranges", () => {
  it("returns the requested inclusive range", () => {
    expect(parseByteRange("bytes=10-19", 100)).toEqual({
      start: 10,
      end: 19,
    });
  });

  it("supports open and suffix ranges", () => {
    expect(parseByteRange("bytes=90-", 100)).toEqual({
      start: 90,
      end: 99,
    });
    expect(parseByteRange("bytes=-10", 100)).toEqual({
      start: 90,
      end: 99,
    });
  });

  it("clamps an end beyond the artifact and rejects invalid ranges", () => {
    expect(parseByteRange("bytes=90-200", 100)).toEqual({
      start: 90,
      end: 99,
    });
    expect(parseByteRange("bytes=100-101", 100)).toBeNull();
    expect(parseByteRange("bytes=20-10", 100)).toBeNull();
    expect(parseByteRange("bytes=0-1,4-5", 100)).toBeNull();
  });

  it("distinguishes a missing range from an invalid one", () => {
    expect(parseByteRange(null, 100)).toBeUndefined();
    expect(parseByteRange("bytes=-0", 100)).toBeNull();
  });
});
