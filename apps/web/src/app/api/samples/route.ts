import { NextResponse } from "next/server";
import { sampleRequestSchema } from "@greenlight/contracts";
import { hasJsonContentType } from "@/lib/request-validation";
import { sampleApiError } from "@/lib/sample-api";
import { createSample, listSamples } from "@/lib/workflow-client";

export async function GET() {
  try {
    return NextResponse.json(await listSamples());
  } catch (error) {
    return sampleApiError(error);
  }
}

export async function POST(request: Request) {
  if (!hasJsonContentType(request))
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  const body = sampleRequestSchema.safeParse(
    await request.json().catch(() => null),
  );
  if (!body.success)
    return NextResponse.json(
      { detail: body.error.issues[0]?.message ?? "Invalid sample settings" },
      { status: 400 },
    );
  try {
    return NextResponse.json(await createSample(body.data), { status: 202 });
  } catch (error) {
    return sampleApiError(error);
  }
}
