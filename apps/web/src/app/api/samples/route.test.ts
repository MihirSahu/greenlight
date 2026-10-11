import { beforeEach, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  create: vi.fn(),
  list: vi.fn(),
  save: vi.fn(),
  start: vi.fn(),
}));
vi.mock("@/lib/workflow-client", () => ({
  createSample: mocks.create,
  listSamples: mocks.list,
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
  saveProcessingConfiguration: mocks.save,
}));
vi.mock(
  "@/lib/request-validation",
  () => import("../../../lib/request-validation"),
);
vi.mock("@/lib/sample-api", () => import("../../../lib/sample-api"));
import { POST } from "./route";
import { WorkflowServiceError } from "@/lib/workflow-client";

const configuration = {
  transcription: {
    model: "turbo",
    language: null,
    device: "cpu",
    computeType: "int8",
    beamSize: 5,
  },
  selection: {
    provider: "openai",
    model: "configured-model",
    promptRevision: "v1",
    chunkSizeWords: 1000,
    chunkOverlapWords: 100,
    minDurationMs: 15000,
    maxDurationMs: 60000,
    silenceGapMs: 500,
    boundaryWindowWords: 10,
    overlapThreshold: 0.8,
    warningThreshold: 50,
    hardCeiling: 200,
  },
  rendering: {
    framingMode: "fit_blur",
    sceneThreshold: 0.3,
    faceSampleIntervalMs: 500,
    captionPreset: "clean-lower-third-v1",
    overlayOpacity: 20,
  },
};
const sourceId = "7aad1e7e-d0a0-44fb-b1fd-bd6510556777";
const candidateId = "42cd7e3f-086c-45e7-a315-cd853aa31f65";
function send(body: unknown, contentType = "application/json") {
  return POST(
    new Request("http://localhost/api/samples", {
      method: "POST",
      headers: { "content-type": contentType },
      body: JSON.stringify(body),
    }),
  );
}
beforeEach(() => {
  vi.resetAllMocks();
  mocks.create.mockResolvedValue({ id: candidateId, status: "queued" });
});

it("queues temporary settings without saving defaults or starting a production run", async () => {
  const response = await send({
    sourceId,
    mode: "auto",
    goal: "most_action",
    quality: "final",
    configuration,
  });
  expect(response.status).toBe(202);
  expect(mocks.create.mock.calls[0]?.[0]).toMatchObject({
    sourceId,
    goal: "most_action",
    quality: "final",
    configuration: { rendering: { overlayOpacity: 20 } },
  });
  expect(mocks.save).not.toHaveBeenCalled();
  expect(mocks.start).not.toHaveBeenCalled();
});
it("accepts existing clips and explicit alternate Auto selection", async () => {
  expect(
    (await send({ sourceId, mode: "existing", candidateId, configuration }))
      .status,
  ).toBe(202);
  expect(
    (
      await send({
        sourceId,
        mode: "auto",
        excludeSampleId: candidateId,
        configuration,
      })
    ).status,
  ).toBe(202);
});
it.each([
  { sourceId, mode: "existing", configuration },
  { sourceId, mode: "auto", candidateId, configuration },
  {
    sourceId,
    mode: "existing",
    candidateId,
    excludeSampleId: candidateId,
    configuration,
  },
  { sourceId: "bad", mode: "auto", configuration },
  { sourceId, mode: "auto", configuration, publish: true },
  {
    sourceId,
    mode: "auto",
    configuration: {
      ...configuration,
      rendering: { ...configuration.rendering, overlayOpacity: 99 },
    },
  },
])("rejects invalid or unsafe sample requests", async (body) => {
  expect((await send(body)).status).toBe(400);
  expect(mocks.create).not.toHaveBeenCalled();
});
it("requires JSON and surfaces workflow errors", async () => {
  expect((await send({}, "text/plain")).status).toBe(415);
  mocks.create.mockRejectedValue(
    new WorkflowServiceError("Source not found", 404),
  );
  expect((await send({ sourceId, mode: "auto", configuration })).status).toBe(
    404,
  );
});
