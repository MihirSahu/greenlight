import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ remove: vi.fn(), start: vi.fn() }));
vi.mock("@/lib/workflow-client", () => ({
  deleteSourceRuns: mocks.remove,
  createWorkflowRun: mocks.start,
  WorkflowServiceError: class extends Error {
    constructor(
      message: string,
      readonly status: number,
    ) {
      super(message);
    }
  },
}));
vi.mock("@/lib/settings-repository", () => ({
  getLatestConfigurationRevision: vi.fn(),
}));
vi.mock("@/lib/request-validation", () => ({
  hasJsonContentType: (request: Request) =>
    request.headers.get("content-type") === "application/json",
}));

import { DELETE } from "./route";
import { WorkflowServiceError } from "@/lib/workflow-client";

const id = "7aad1e7e-d0a0-44fb-b1fd-bd6510556777";
function send(
  body: unknown = { confirmed: true },
  sourceId = id,
  contentType = "application/json",
) {
  return DELETE(
    new Request(`http://localhost/api/sources/${sourceId}/runs`, {
      method: "DELETE",
      headers: { "content-type": contentType },
      body: JSON.stringify(body),
    }),
    { params: Promise.resolve({ sourceId }) },
  );
}
beforeEach(() => {
  vi.resetAllMocks();
  mocks.remove.mockResolvedValue({
    sourceId: id,
    deletedRuns: 1,
    deletedClips: 2,
    warning: null,
  });
});
it("deletes only the confirmed source without starting a new run", async () => {
  expect((await send()).status).toBe(200);
  expect(mocks.remove).toHaveBeenCalledExactlyOnceWith(id);
  expect(mocks.start).not.toHaveBeenCalled();
});
it.each([{}, { confirmed: false }, null])(
  "requires explicit confirmation: %j",
  async (body) => {
    expect((await send(body)).status).toBe(400);
    expect(mocks.remove).not.toHaveBeenCalled();
  },
);
it("rejects invalid source IDs and non-JSON requests", async () => {
  expect((await send({ confirmed: true }, "bad-id")).status).toBe(400);
  expect((await send({ confirmed: true }, id, "text/plain")).status).toBe(415);
  expect(mocks.remove).not.toHaveBeenCalled();
});
it("reports active worker conflicts", async () => {
  mocks.remove.mockRejectedValue(
    new WorkflowServiceError("Pause processing first", 409),
  );
  const response = await send();
  expect(response.status).toBe(409);
  expect(await response.json()).toEqual({ detail: "Pause processing first" });
});
