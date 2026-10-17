import { NextResponse } from "next/server";
import { z } from "zod";

import { publicationActionSchema } from "@greenlight/contracts";

import { hasJsonContentType } from "@/lib/request-validation";
import {
  requestPublicationAction,
  WorkflowServiceError,
} from "@/lib/workflow-client";

const uploadIdSchema = z.string().uuid();

export async function POST(
  request: Request,
  context: { params: Promise<{ uploadId: string }> },
) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const parsed = publicationActionSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Invalid publication action" },
      { status: 400 },
    );
  }
  const uploadId = uploadIdSchema.safeParse((await context.params).uploadId);
  if (!uploadId.success) {
    return NextResponse.json(
      { detail: "Invalid publication ID" },
      { status: 400 },
    );
  }
  try {
    return NextResponse.json(
      await requestPublicationAction(uploadId.data, parsed.data.action),
    );
  } catch (error) {
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    return NextResponse.json(
      {
        detail:
          error instanceof Error ? error.message : "Publication action failed",
      },
      { status },
    );
  }
}
