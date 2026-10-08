import { NextResponse } from "next/server";

import { startYouTubeOAuth, WorkflowServiceError } from "@/lib/workflow-client";

export async function GET() {
  let authorizationUrl: string;
  try {
    authorizationUrl = await startYouTubeOAuth();
  } catch (error) {
    const message =
      error instanceof Error ? error.message : "YouTube connection failed";
    const status = error instanceof WorkflowServiceError ? error.status : 503;
    const params = new URLSearchParams({ youtube: "error", detail: message });
    return new Response(null, {
      status: status >= 500 ? 307 : 303,
      headers: { Location: `/publications?${params}` },
    });
  }
  return NextResponse.redirect(authorizationUrl);
}
