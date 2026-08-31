import { NextResponse } from "next/server";

import { startYouTubeOAuth, WorkflowServiceError } from "@/lib/workflow-client";

export async function GET(request: Request) {
  let authorizationUrl: string;
  try {
    authorizationUrl = await startYouTubeOAuth();
  } catch (error) {
    const message =
      error instanceof Error ? error.message : "YouTube connection failed";
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    return NextResponse.redirect(
      new URL(
        `/publications?youtube=error&detail=${encodeURIComponent(message)}`,
        request.url,
      ),
      { status: status >= 500 ? 307 : 303 },
    );
  }
  return NextResponse.redirect(authorizationUrl);
}
