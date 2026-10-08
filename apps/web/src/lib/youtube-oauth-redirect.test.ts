import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ complete: vi.fn(), start: vi.fn() }));
vi.mock("@/lib/workflow-client", () => ({
  completeYouTubeOAuth: mocks.complete,
  startYouTubeOAuth: mocks.start,
  WorkflowServiceError: class extends Error {
    constructor(
      message: string,
      readonly status: number,
    ) {
      super(message);
    }
  },
}));

import { GET as callback } from "../app/api/youtube/oauth/callback/route";
import { GET as start } from "../app/api/youtube/oauth/start/route";
import { WorkflowServiceError } from "@/lib/workflow-client";

beforeEach(() => {
  vi.resetAllMocks();
  mocks.complete.mockResolvedValue({ connected: true });
});

function request(query: string) {
  return new Request(
    `http://0.0.0.0:3000/api/youtube/oauth/callback?${query}`,
    {
      headers: { host: "127.0.0.1:3000" },
    },
  );
}

it.each([
  "http://127.0.0.1:3000",
  "http://localhost:3000",
  "http://[::1]:3000",
])(
  "returns the connected callback to the browser's origin: %s",
  async (browserOrigin) => {
    const response = await callback(request("code=test-code&state=test-state"));
    expect(mocks.complete).toHaveBeenCalledExactlyOnceWith(
      "test-code",
      "test-state",
    );
    expect(response.status).toBe(303);
    expect(response.headers.get("location")).toBe(
      "/publications?youtube=connected",
    );
    expect(
      new URL(response.headers.get("location")!, browserOrigin).origin,
    ).toBe(browserOrigin);
  },
);

it.each([
  ["error=access_denied", "access_denied"],
  ["state=test-state", "The YouTube callback was incomplete"],
])(
  "keeps callback errors on the browser's origin: %s",
  async (query, detail) => {
    const response = await callback(request(query));
    const location = response.headers.get("location")!;
    expect(location.startsWith("/publications?")).toBe(true);
    const destination = new URL(location, "http://127.0.0.1:3000");
    expect(destination.searchParams.get("youtube")).toBe("error");
    expect(destination.searchParams.get("detail")).toBe(detail);
    expect(mocks.complete).not.toHaveBeenCalled();
  },
);

it("returns exchange failures without leaking callback credentials into the redirect", async () => {
  mocks.complete.mockRejectedValue(new Error("Connection failed & retry"));
  const response = await callback(request("code=test-code&state=test-state"));
  const location = response.headers.get("location")!;
  expect(location.startsWith("/publications?")).toBe(true);
  const destination = new URL(location, "http://127.0.0.1:3000");
  expect(destination.searchParams.get("detail")).toBe(
    "Connection failed & retry",
  );
  expect(destination.searchParams.get("youtube")).toBe("error");
  expect(destination.searchParams.has("code")).toBe(false);
  expect(destination.searchParams.has("state")).toBe(false);
});

it.each([
  [503, 307],
  [400, 303],
])("returns OAuth start failures locally: %i", async (status, expected) => {
  mocks.start.mockRejectedValue(
    new WorkflowServiceError("Connection failed & retry", status),
  );
  const response = await start();
  expect(response.status).toBe(expected);
  expect(response.headers.get("location")?.startsWith("/publications?")).toBe(
    true,
  );
  const destination = new URL(
    response.headers.get("location")!,
    "http://127.0.0.1:3000",
  );
  expect(destination.searchParams.get("detail")).toBe(
    "Connection failed & retry",
  );
});

it("still redirects OAuth authorization to Google", async () => {
  const authorization =
    "https://accounts.google.com/o/oauth2/v2/auth?state=test-state";
  mocks.start.mockResolvedValue(authorization);
  const response = await start();
  expect(response.headers.get("location")).toBe(authorization);
});
