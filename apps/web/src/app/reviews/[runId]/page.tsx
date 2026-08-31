import { notFound } from "next/navigation";

import { ReviewStudio } from "@/components/review-studio";
import {
  getReviewRun,
  publicationMetadataDefaults,
  ReviewNotFoundError,
} from "@/lib/review-repository";

export const dynamic = "force-dynamic";

export default async function ReviewRunPage({
  params,
}: {
  params: Promise<{ runId: string }>;
}) {
  const { runId } = await params;
  let run;
  try {
    run = await getReviewRun(runId);
  } catch (error) {
    if (error instanceof ReviewNotFoundError) notFound();
    throw error;
  }
  return (
    <ReviewStudio
      run={{
        ...run,
        candidates: run.candidates.map((candidate) => ({
          ...candidate,
          metadataDefaults: publicationMetadataDefaults(candidate),
        })),
      }}
    />
  );
}
