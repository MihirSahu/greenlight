import { workflowActionRequestSchema } from "@greenlight/contracts";
import { NextResponse } from "next/server";

import {
  sendWorkflowAction,
  WorkflowServiceError,
} from "@/lib/workflow-client";
import { hasJsonContentType } from "@/lib/request-validation";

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
  const parsed = workflowActionRequestSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Invalid workflow action" },
      { status: 400 },
    );
  }
  const { runId } = await context.params;
  try {
    return NextResponse.json(
      await sendWorkflowAction(runId, parsed.data.action, {
        candidateHardCeiling: parsed.data.candidateHardCeiling,
      }),
    );
  } catch (error) {
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    return NextResponse.json(
      {
        detail:
          error instanceof Error
            ? error.message
            : "Workflow service unavailable",
      },
      { status },
    );
  }
}
