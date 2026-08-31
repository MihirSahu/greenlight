export const UNSAVED_REVIEW_CHANGES_MESSAGE =
  "Discard the unsaved metadata changes for this clip?";

export function shouldSelectReviewCandidate({
  currentId,
  busyCandidateId,
  dirtyCandidateId,
  nextId,
  confirmDiscard,
}: {
  currentId: string | undefined;
  busyCandidateId: string | undefined;
  dirtyCandidateId: string | undefined;
  nextId: string;
  confirmDiscard: () => boolean;
}) {
  if (currentId === nextId) return false;
  if (currentId === busyCandidateId) return false;
  if (currentId === dirtyCandidateId && !confirmDiscard()) return false;
  return true;
}
