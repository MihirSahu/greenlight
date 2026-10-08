import { publicationMetadataSchema } from "@greenlight/contracts";
import { NextResponse } from "next/server";
import { z } from "zod";

import { hasJsonContentType } from "@/lib/request-validation";
import {
  getSceneMetadataCandidate,
  publicationMetadataDefaults,
  ReviewConflictError,
  ReviewNotFoundError,
  updateCandidateReview,
} from "@/lib/review-repository";
import { videoNameFromPath, needsSceneMetadata } from "@/lib/scene-metadata";
import {
  generateSceneMetadata,
  WorkflowServiceError,
} from "@/lib/workflow-client";

const requestSchema = z.object({
  expectedMetadataRevision: z.number().int().positive(),
  expectedReviewRevision: z.number().int().positive(),
  replaceExisting: z.boolean().default(false),
});

export async function POST(
  request: Request,
  context: { params: Promise<{ candidateId: string }> },
) {
  if (!hasJsonContentType(request))
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  const id = z
    .string()
    .uuid()
    .safeParse((await context.params).candidateId);
  const input = requestSchema.safeParse(await request.json().catch(() => null));
  if (!id.success || !input.success)
    return NextResponse.json(
      { detail: "Invalid scene description request" },
      { status: 400 },
    );
  try {
    const candidate = await getSceneMetadataCandidate(id.data);
    if (
      candidate.runStatus !== "waiting_for_review" ||
      candidate.reviewStatus !== "pending" ||
      (!needsSceneMetadata(candidate) && !input.data.replaceExisting) ||
      candidate.publicationMetadataRevision !==
        input.data.expectedMetadataRevision ||
      candidate.reviewRevision !== input.data.expectedReviewRevision
    ) {
      throw new ReviewConflictError(
        "This clip already has saved metadata or its review changed; reload the review",
      );
    }
    const generated = await generateSceneMetadata(
      videoNameFromPath(candidate.sourcePath),
      candidate.transcriptExcerpt,
    );
    const metadata = publicationMetadataSchema.parse({
      ...publicationMetadataDefaults(candidate),
      ...generated,
    });
    const updated = await updateCandidateReview(
      id.data,
      {
        action: "save_metadata",
        expectedMetadataRevision: input.data.expectedMetadataRevision,
        metadata,
      },
      input.data.expectedReviewRevision,
    );
    return NextResponse.json({ ...updated, metadata });
  } catch (error) {
    const status =
      error instanceof ReviewNotFoundError
        ? 404
        : error instanceof ReviewConflictError
          ? 409
          : error instanceof WorkflowServiceError
            ? error.status
            : 503;
    const detail =
      error instanceof ReviewNotFoundError ||
      error instanceof ReviewConflictError ||
      error instanceof WorkflowServiceError
        ? error.message
        : "The scene description could not be generated. Retry or enter your own.";
    return NextResponse.json({ detail }, { status });
  }
}
