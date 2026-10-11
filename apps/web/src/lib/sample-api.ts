import { NextResponse } from "next/server";
import { WorkflowServiceError } from "@/lib/workflow-client";

export function sampleApiError(error: unknown) {
  return NextResponse.json(
    {
      detail:
        error instanceof Error ? error.message : "Samples are unavailable",
    },
    { status: error instanceof WorkflowServiceError ? error.status : 503 },
  );
}
