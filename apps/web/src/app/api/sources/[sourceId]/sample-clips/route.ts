import { NextResponse } from "next/server";
import { z } from "zod";
import { listSampleClips } from "@/lib/workflow-client";
import { sampleApiError } from "@/lib/sample-api";

export async function GET(
  request: Request,
  context: { params: Promise<{ sourceId: string }> },
) {
  const id = z
    .string()
    .uuid()
    .safeParse((await context.params).sourceId);
  const offset = z.coerce
    .number()
    .int()
    .nonnegative()
    .safeParse(new URL(request.url).searchParams.get("offset") ?? 0);
  if (!id.success || !offset.success)
    return NextResponse.json(
      { detail: "Invalid source or clip page" },
      { status: 400 },
    );
  try {
    return NextResponse.json(await listSampleClips(id.data, offset.data));
  } catch (error) {
    return sampleApiError(error);
  }
}
