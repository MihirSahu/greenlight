import { NextResponse } from "next/server";

import { updateWorkflowControlSchema } from "@greenlight/contracts";

import { hasJsonContentType } from "@/lib/request-validation";
import {
  getWorkflowControl,
  setWorkflowPaused,
  WorkflowServiceError,
} from "@/lib/workflow-client";

export async function GET() {
  try {
    return NextResponse.json(await getWorkflowControl());
  } catch (error) {
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    return NextResponse.json(
      {
        detail:
          error instanceof Error ? error.message : "Control state unavailable",
      },
      { status },
    );
  }
}

export async function PUT(request: Request) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const parsed = updateWorkflowControlSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Invalid control state" },
      { status: 400 },
    );
  }
  try {
    return NextResponse.json(
      await setWorkflowPaused(parsed.data.processingPaused),
    );
  } catch (error) {
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    return NextResponse.json(
      {
        detail:
          error instanceof Error ? error.message : "Control update failed",
      },
      { status },
    );
  }
}
