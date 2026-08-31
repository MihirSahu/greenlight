import { NextResponse } from "next/server";

import { getWorkflowHealth, WorkflowServiceError } from "@/lib/workflow-client";

export async function GET() {
  try {
    return NextResponse.json(await getWorkflowHealth());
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
