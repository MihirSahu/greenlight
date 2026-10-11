import { NextResponse } from "next/server";
import { z } from "zod";
import { getSampleVideo } from "@/lib/workflow-client";
import { sampleApiError } from "@/lib/sample-api";

export async function GET(
  request: Request,
  context: { params: Promise<{ sampleId: string }> },
) {
  const id = z
    .string()
    .uuid()
    .safeParse((await context.params).sampleId);
  if (!id.success)
    return NextResponse.json({ detail: "Sample not found" }, { status: 404 });
  try {
    const response = await getSampleVideo(
      id.data,
      request.headers.get("range"),
      request.signal,
    );
    if (![200, 206, 416].includes(response.status)) {
      await response.body?.cancel();
      return NextResponse.json(
        { detail: "Sample video unavailable" },
        { status: response.status },
      );
    }
    const headers = new Headers({ "cache-control": "private, no-store" });
    for (const name of [
      "content-type",
      "content-length",
      "content-range",
      "accept-ranges",
    ]) {
      const value = response.headers.get(name);
      if (value) headers.set(name, value);
    }
    return new Response(response.body, { status: response.status, headers });
  } catch (error) {
    return sampleApiError(error);
  }
}
