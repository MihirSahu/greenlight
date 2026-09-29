import { describe, expect, it } from "vitest";
import { videoNameFromPath, needsSceneMetadata } from "./scene-metadata";

describe("scene metadata inputs", () => {
  it.each([
    ["/sources/Product.Demo.Day.2026.1080p.mp4", "Product Demo Day (2026)"],
    ["/sources/Product Demo Day (2026).mp4", "Product Demo Day (2026)"],
    ["video_name.1080p.mp4", "video name"],
    ["2001 A Space Odyssey.mp4", "2001 A Space Odyssey"],
  ])("extracts the video name from %s", (path, expected) => {
    expect(videoNameFromPath(path)).toBe(expected);
  });
  it("generates only for pending clips without saved text", () => {
    expect(
      needsSceneMetadata({ reviewStatus: "pending", publicationMetadata: {} }),
    ).toBe(true);
    for (const publicationMetadata of [
      { title: "My title" },
      { description: "My description" },
    ]) {
      expect(
        needsSceneMetadata({ reviewStatus: "pending", publicationMetadata }),
      ).toBe(false);
    }
    expect(
      needsSceneMetadata({ reviewStatus: "approved", publicationMetadata: {} }),
    ).toBe(false);
  });
});
