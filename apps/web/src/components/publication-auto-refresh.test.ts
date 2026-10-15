import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  router: { refresh: vi.fn() },
  effects: [] as Array<() => (() => void) | void>,
}));
vi.mock("next/navigation", () => ({ useRouter: () => mocks.router }));
vi.mock("@/components/ui/button", () => ({ Button: () => null }));
vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useEffect: (effect: () => (() => void) | void) => mocks.effects.push(effect),
}));

import { PublicationAutoRefresh } from "./publication-availability";

let visibility: string;
let visibilityListener: () => void;
let cleanup: (() => void) | void;
const add = vi.fn((_event, listener) => {
  visibilityListener = listener;
});
const remove = vi.fn();

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
  mocks.effects.length = 0;
  visibility = "visible";
  vi.stubGlobal("document", {
    get visibilityState() {
      return visibility;
    },
    addEventListener: add,
    removeEventListener: remove,
  });
});
afterEach(() => {
  cleanup?.();
  cleanup = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});
function mount(active: boolean) {
  PublicationAutoRefresh({ active });
  cleanup = mocks.effects[0]();
}

describe("publication progress refresh", () => {
  it("refreshes queued/running work promptly rather than leaving stale action buttons", () => {
    mount(true);
    vi.advanceTimersByTime(3_000);
    expect(mocks.router.refresh).toHaveBeenCalledTimes(1);
  });
  it("uses the slower observation interval while awaiting operator action", () => {
    mount(false);
    vi.advanceTimersByTime(29_999);
    expect(mocks.router.refresh).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(mocks.router.refresh).toHaveBeenCalledTimes(1);
  });
  it("refreshes immediately when returning to a previously hidden tab", () => {
    visibility = "hidden";
    mount(true);
    vi.advanceTimersByTime(6_000);
    expect(mocks.router.refresh).not.toHaveBeenCalled();
    visibility = "visible";
    visibilityListener();
    expect(mocks.router.refresh).toHaveBeenCalledTimes(1);
  });
  it("removes timers and listeners on unmount", () => {
    mount(true);
    cleanup?.();
    cleanup = undefined;
    vi.advanceTimersByTime(30_000);
    expect(mocks.router.refresh).not.toHaveBeenCalled();
    expect(remove).toHaveBeenCalledWith("visibilitychange", visibilityListener);
  });
});
