import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ refresh: vi.fn() }));
vi.mock("@/lib/workflow-client", () => ({
  refreshPublicationAvailability: mocks.refresh,
  WorkflowServiceError: class extends Error {
    constructor(
      message: string,
      public status: number,
    ) {
      super(message);
    }
  },
}));
import { POST } from "./route";
import { WorkflowServiceError } from "@/lib/workflow-client";
const id = "11111111-1111-4111-8111-111111111111";
const call = (uploadId = id) =>
  POST(new Request("http://localhost/api", { method: "POST" }), {
    params: Promise.resolve({ uploadId }),
  });

beforeEach(() => vi.clearAllMocks());
describe("publication availability refresh", () => {
  it("validates IDs before contacting the worker", async () => {
    expect((await call("bad-id")).status).toBe(400);
    expect(mocks.refresh).not.toHaveBeenCalled();
  });
  it("returns the persisted observation", async () => {
    mocks.refresh.mockResolvedValue({
      status: "blocked_worldwide",
      strikeStatus: "unknown",
    });
    const response = await call();
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({
      status: "blocked_worldwide",
      strikeStatus: "unknown",
    });
    expect(mocks.refresh).toHaveBeenCalledWith(id);
  });
  it.each([404, 409, 503])("preserves worker error %i", async (status) => {
    mocks.refresh.mockRejectedValue(
      new WorkflowServiceError("Unavailable", status),
    );
    expect((await call()).status).toBe(status);
  });
});
