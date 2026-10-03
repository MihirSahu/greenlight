import { NextResponse } from "next/server";
import { z } from "zod";

import {
  createWorkflowRun,
  deleteSourceRuns,
  WorkflowServiceError,
} from "@/lib/workflow-client";
import { hasJsonContentType } from "@/lib/request-validation";
import { getLatestConfigurationRevision } from "@/lib/settings-repository";

const sourceRunStartRequestSchema = z.object({}).strict();

export async function DELETE(
  request: Request,
  context: { params: Promise<{ sourceId: string }> },
) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const body = z
    .object({ confirmed: z.literal(true) })
    .strict()
    .safeParse(await request.json().catch(() => null));
  const { sourceId } = await context.params;
  if (!body.success || !z.string().uuid().safeParse(sourceId).success) {
    return NextResponse.json(
      { detail: "Confirm deletion for a valid source" },
      { status: 400 },
    );
  }
  try {
    return NextResponse.json(await deleteSourceRuns(sourceId));
  } catch (error) {
    return NextResponse.json(
      {
        detail: error instanceof Error ? error.message : "Source reset failed",
      },
      { status: error instanceof WorkflowServiceError ? error.status : 503 },
    );
  }
}

export async function POST(
  request: Request,
  context: { params: Promise<{ sourceId: string }> },
) {
  if (!hasJsonContentType(request)) {
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  }
  const parsed = sourceRunStartRequestSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!parsed.success) {
    return NextResponse.json(
      { detail: "Invalid workflow configuration" },
      { status: 400 },
    );
  }
  const { sourceId } = await context.params;
  try {
    const configRevision = await getLatestConfigurationRevision();
    return NextResponse.json(
      await createWorkflowRun(sourceId, configRevision),
      { status: 201 },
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
