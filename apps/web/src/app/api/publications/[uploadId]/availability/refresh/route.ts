import { NextResponse } from "next/server";
import { z } from "zod";
import {
  refreshPublicationAvailability,
  WorkflowServiceError,
} from "@/lib/workflow-client";

export async function POST(
  _request: Request,
  context: { params: Promise<{ uploadId: string }> },
) {
  const id = z
    .string()
    .uuid()
    .safeParse((await context.params).uploadId);
  if (!id.success) {
    return NextResponse.json(
      { detail: "Invalid publication ID" },
      { status: 400 },
    );
  }
  try {
    return NextResponse.json(await refreshPublicationAvailability(id.data));
  } catch (error) {
    return NextResponse.json(
      {
        detail:
          error instanceof Error ? error.message : "Availability check failed",
      },
      { status: error instanceof WorkflowServiceError ? error.status : 503 },
    );
  }
}
