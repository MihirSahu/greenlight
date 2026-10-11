import { NextResponse } from "next/server";
import { z } from "zod";
import { listSourcePage } from "@/lib/workflow-client";
import { sampleApiError } from "@/lib/sample-api";

export async function GET(request: Request) {
  const offset = z.coerce
    .number()
    .int()
    .nonnegative()
    .safeParse(new URL(request.url).searchParams.get("offset") ?? 0);
  if (!offset.success)
    return NextResponse.json(
      { detail: "Invalid source page" },
      { status: 400 },
    );
  try {
    return NextResponse.json(
      await listSourcePage({ limit: 200, offset: offset.data }),
    );
  } catch (error) {
    return sampleApiError(error);
  }
}
