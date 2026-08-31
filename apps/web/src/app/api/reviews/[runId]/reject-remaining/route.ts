import { rejectRemainingRequestSchema } from "@greenlight/contracts";
import { NextResponse } from "next/server";
import { z } from "zod";

import { hasJsonContentType } from "@/lib/request-validation";
import {
  rejectRemainingCandidates,
  ReviewConflictError,
  ReviewNotFoundError,
} from "@/lib/review-repository";

const runIdSchema = z.string().uuid();

export async function POST(
  request: Request,
  context: { params: Promise<{ runId: string }> },
) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const runId = runIdSchema.safeParse((await context.params).runId);
  const body = rejectRemainingRequestSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!runId.success || !body.success) {
    return NextResponse.json(
      { detail: "Invalid review action" },
      { status: 400 },
    );
  }
  try {
    const rejected = await rejectRemainingCandidates(
      runId.data,
      body.data.expectedRunStateRevision,
    );
    return NextResponse.json({ rejected });
  } catch (error) {
    if (error instanceof ReviewNotFoundError) {
      return NextResponse.json({ detail: error.message }, { status: 404 });
    }
    if (error instanceof ReviewConflictError) {
      return NextResponse.json({ detail: error.message }, { status: 409 });
    }
    return NextResponse.json(
      { detail: "Remaining candidates could not be rejected" },
      { status: 503 },
    );
  }
}
