import type { Source } from "@greenlight/contracts";

export function canStartSource(
  source: Pick<Source, "activeRunStatus">,
): boolean {
  return source.activeRunStatus === null;
}
