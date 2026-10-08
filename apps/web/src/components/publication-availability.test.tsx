import { describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import type { ViewingAvailability } from "@greenlight/contracts";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("@tanstack/react-query", () => ({
  useMutation: () => ({ isPending: false, mutate: vi.fn() }),
}));
vi.mock("@/components/ui/button", () => ({
  Button: ({ children }: { children: React.ReactNode }) =>
    createElement("button", null, children),
}));
import { PublicationAvailability } from "./publication-availability";

const observation: ViewingAvailability = {
  status: "blocked_worldwide",
  reason: "YouTube reports viewing blocked worldwide",
  checkedAt: "2026-10-08T17:00:00Z",
  lastSuccessfulCheckAt: "2026-10-08T17:00:00Z",
  allowedCountries: null,
  blockedCountries: ["US"],
  evidence: {},
  error: null,
  failureCount: 0,
  claimStatus: "unknown",
  strikeStatus: "unknown",
};
const render = (availability: ViewingAvailability | null) =>
  renderToStaticMarkup(
    createElement(PublicationAvailability, {
      uploadId: "upload-1",
      videoId: "video-1",
      availability,
    }),
  );
describe("viewing availability display", () => {
  it("shows a viewing block separately from upload success with inspection controls", () => {
    const html = render(observation);
    expect(html).toContain("Viewing: Blocked worldwide");
    expect(html).toContain("2026-10-08 17:00:00 UTC");
    expect(html).toContain("Refresh status");
    expect(html).toContain("https://studio.youtube.com/video/video-1/edit");
    expect(html).not.toContain("No strike");
  });
  it("does not treat unchecked historical uploads as viewable", () => {
    expect(render(null)).toContain("Checking viewing availability");
  });
  it("exposes an allow list as allowed only in those countries", () => {
    expect(
      render({
        ...observation,
        status: "restricted",
        allowedCountries: ["US", "CA"],
        blockedCountries: null,
      }),
    ).toContain("Allowed only in: US, CA");
  });
  it("shows check errors without asserting availability", () => {
    const html = render({
      ...observation,
      status: "unknown",
      error: "Reconnect channel",
    });
    expect(html).toContain("Viewing availability unknown");
    expect(html).toContain("Reconnect channel");
  });
});
