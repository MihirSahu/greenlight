import { NextResponse } from "next/server";

import { completeYouTubeOAuth } from "@/lib/workflow-client";

export async function GET(request: Request) {
  const url = new URL(request.url);
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  const oauthError = url.searchParams.get("error");
  let result = "connected";
  let detail = "";
  if (oauthError) {
    result = "error";
    detail = oauthError;
  } else if (!code || !state) {
    result = "error";
    detail = "The YouTube callback was incomplete";
  } else {
    try {
      await completeYouTubeOAuth(code, state);
    } catch (error) {
      result = "error";
      detail =
        error instanceof Error ? error.message : "YouTube connection failed";
    }
  }
  const destination = new URL("/publications", url.origin);
  destination.searchParams.set("youtube", result);
  if (detail) destination.searchParams.set("detail", detail);
  return NextResponse.redirect(destination);
}
