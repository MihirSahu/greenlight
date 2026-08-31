import { describe, expect, it } from "vitest";

import {
  hasJsonContentType,
  isAllowedLoopbackHost,
} from "./request-validation";

describe("mutation request validation", () => {
  it("accepts JSON with optional charset parameters", () => {
    const request = new Request("http://127.0.0.1/api/workflows", {
      headers: { "content-type": "Application/JSON; charset=utf-8" },
    });

    expect(hasJsonContentType(request)).toBe(true);
  });

  it("rejects browser-simple and missing content types", () => {
    expect(
      hasJsonContentType(
        new Request("http://127.0.0.1/api/workflows", {
          headers: { "content-type": "text/plain" },
        }),
      ),
    ).toBe(false);
    expect(
      hasJsonContentType(new Request("http://127.0.0.1/api/workflows")),
    ).toBe(false);
  });
});

describe("loopback host validation", () => {
  it.each(["127.0.0.1:3000", "127.0.0.2", "localhost:3000", "[::1]:3000"])(
    "accepts %s",
    (host) => {
      expect(isAllowedLoopbackHost(host)).toBe(true);
    },
  );

  it.each([
    null,
    "attacker.example",
    "attacker.example:3000",
    "user@127.0.0.1",
  ])("rejects %s", (host) => {
    expect(isAllowedLoopbackHost(host)).toBe(false);
  });
});
