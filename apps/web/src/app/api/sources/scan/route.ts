import { sourceScanRequestSchema } from "@greenlight/contracts";
import { NextResponse } from "next/server";

import { hasJsonContentType } from "@/lib/request-validation";
import { scanSources, WorkflowServiceError } from "@/lib/workflow-client";

export async function POST(request: Request) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const parsed = sourceScanRequestSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Owned-media acknowledgement is required" },
      { status: 400 },
    );
  }
  try {
    return NextResponse.json(await scanSources());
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
