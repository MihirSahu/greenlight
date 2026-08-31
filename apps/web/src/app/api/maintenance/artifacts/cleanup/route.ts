import {
  artifactCleanupRequestSchema,
  artifactCleanupResponseSchema,
} from "@greenlight/contracts";
import { NextResponse } from "next/server";

import { hasJsonContentType } from "@/lib/request-validation";
import { cleanupArtifacts, WorkflowServiceError } from "@/lib/workflow-client";

export async function POST(request: Request) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const parsed = artifactCleanupRequestSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Invalid artifact cleanup request" },
      { status: 400 },
    );
  }
  try {
    return NextResponse.json(
      artifactCleanupResponseSchema.parse(
        await cleanupArtifacts(
          parsed.data.confirmDeletion,
          parsed.data.previewToken,
        ),
      ),
    );
  } catch (error) {
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    return NextResponse.json(
      {
        detail:
          error instanceof Error ? error.message : "Artifact cleanup failed",
      },
      { status },
    );
  }
}
