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
  const params = new URLSearchParams({ youtube: result });
  if (detail) params.set("detail", detail);
  // Let the browser resolve its own origin; request.url can contain Docker's
  // 0.0.0.0 bind address even when the incoming Host is 127.0.0.1.
  return new Response(null, {
    status: 303,
    headers: { Location: `/publications?${params}` },
  });
}
