export function videoNameFromPath(sourcePath: string): string {
  const filename = sourcePath.split("/").at(-1) ?? sourcePath;
  const stem = filename.replace(/\.[^.]+$/, "").replace(/[._]+/g, " ");
  const year = /[\s(\[]((?:19|20)\d{2})\b/u.exec(stem);
  if (year && year.index > 0) {
    return `${stem.slice(0, year.index).trim()} (${year[1]})`;
  }
  return (
    stem
      .split(/\b(?:\d{3,4}p)\b/iu)[0]!
      .trim() || filename
  );
}

export function needsSceneMetadata(candidate: {
  reviewStatus: string;
  publicationMetadata: Record<string, unknown>;
}): boolean {
  return (
    candidate.reviewStatus === "pending" &&
    !Object.hasOwn(candidate.publicationMetadata, "title") &&
    !Object.hasOwn(candidate.publicationMetadata, "description")
  );
}
