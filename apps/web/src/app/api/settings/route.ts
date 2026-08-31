import { processingConfigurationUpdateSchema } from "@greenlight/contracts";
import { NextResponse } from "next/server";

import { hasJsonContentType } from "@/lib/request-validation";
import { ReviewConflictError } from "@/lib/review-repository";
import {
  getProcessingConfiguration,
  saveProcessingConfiguration,
} from "@/lib/settings-repository";
import {
  validateWorkflowConfiguration,
  WorkflowServiceError,
} from "@/lib/workflow-client";

export async function GET() {
  try {
    return NextResponse.json(await getProcessingConfiguration());
  } catch {
    return NextResponse.json(
      { detail: "Settings are unavailable" },
      { status: 503 },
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
  const body = processingConfigurationUpdateSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!body.success) {
    return NextResponse.json(
      { detail: "Processing settings are invalid", issues: body.error.issues },
      { status: 400 },
    );
  }
  try {
    await validateWorkflowConfiguration(body.data.configuration);
    return NextResponse.json(
      await saveProcessingConfiguration(
        body.data.expectedRevision,
        body.data.configuration,
      ),
    );
  } catch (error) {
    if (error instanceof ReviewConflictError) {
      return NextResponse.json({ detail: error.message }, { status: 409 });
    }
    if (error instanceof WorkflowServiceError) {
      return NextResponse.json(
        { detail: error.message },
        { status: error.status },
      );
    }
    return NextResponse.json(
      { detail: "Processing settings could not be saved" },
      { status: 503 },
    );
  }
}
