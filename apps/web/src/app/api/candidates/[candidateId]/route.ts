import { candidateReviewActionSchema } from "@greenlight/contracts";
import { NextResponse } from "next/server";
import { z } from "zod";

import { hasJsonContentType } from "@/lib/request-validation";
import {
  ReviewConflictError,
  ReviewNotFoundError,
  updateCandidateReview,
} from "@/lib/review-repository";

const candidateIdSchema = z.string().uuid();

export async function PATCH(
  request: Request,
  context: { params: Promise<{ candidateId: string }> },
) {
  if (!hasJsonContentType(request))
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  const candidateId = candidateIdSchema.safeParse(
    (await context.params).candidateId,
  );
  const body = candidateReviewActionSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!candidateId.success || !body.success)
    return NextResponse.json(
      { detail: "Invalid review action" },
      { status: 400 },
    );
  try {
    return NextResponse.json(
      await updateCandidateReview(candidateId.data, body.data),
    );
  } catch (error) {
    if (error instanceof ReviewNotFoundError)
      return NextResponse.json({ detail: error.message }, { status: 404 });
    if (error instanceof ReviewConflictError)
      return NextResponse.json({ detail: error.message }, { status: 409 });
    return NextResponse.json(
      { detail: "The review decision could not be saved" },
      { status: 503 },
    );
  }
}
