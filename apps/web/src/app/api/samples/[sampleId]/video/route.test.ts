import { expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ video: vi.fn() }));
vi.mock("@/lib/workflow-client", () => ({
  getSampleVideo: mocks.video,
  WorkflowServiceError: class extends Error {},
}));
import { GET } from "./route";
vi.mock("@/lib/sample-api", () => import("../../../../../lib/sample-api"));
const sampleId = "7aad1e7e-d0a0-44fb-b1fd-bd6510556777";

it("proxies range playback without forwarding internal headers", async () => {
  mocks.video.mockResolvedValue(
    new Response("abc", {
      status: 206,
      headers: {
        "content-type": "video/mp4",
        "content-length": "3",
        "content-range": "bytes 0-2/12",
        "accept-ranges": "bytes",
        "x-internal-secret": "hidden",
      },
    }),
  );
  const result = await GET(
    new Request("http://localhost/video", { headers: { range: "bytes=0-2" } }),
    { params: Promise.resolve({ sampleId }) },
  );
  expect(mocks.video.mock.calls.at(-1)?.slice(0, 2)).toEqual([
    sampleId,
    "bytes=0-2",
  ]);
  expect(result.status).toBe(206);
  expect(result.headers.get("content-range")).toBe("bytes 0-2/12");
  expect(result.headers.get("x-internal-secret")).toBeNull();
  expect(await result.text()).toBe("abc");
});
it("rejects invalid IDs before requesting media", async () => {
  mocks.video.mockClear();
  const result = await GET(new Request("http://localhost/video"), {
    params: Promise.resolve({ sampleId: "bad" }),
  });
  expect(result.status).toBe(404);
  expect(mocks.video).not.toHaveBeenCalled();
});
