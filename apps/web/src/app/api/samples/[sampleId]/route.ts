import { NextResponse } from "next/server";
import { z } from "zod";
import { hasJsonContentType } from "@/lib/request-validation";
import { sampleApiError } from "@/lib/sample-api";
import { deleteSample, getSample } from "@/lib/workflow-client";

type Context = { params: Promise<{ sampleId: string }> };

export async function GET(_request: Request, context: Context) {
  const id = z
    .string()
    .uuid()
    .safeParse((await context.params).sampleId);
  if (!id.success)
    return NextResponse.json({ detail: "Sample not found" }, { status: 404 });
  try {
    return NextResponse.json(await getSample(id.data));
  } catch (error) {
    return sampleApiError(error);
  }
}

export async function DELETE(request: Request, context: Context) {
  if (!hasJsonContentType(request))
    return NextResponse.json(
      { detail: "Content-Type must be application/json" },
      { status: 415 },
    );
  const id = z
    .string()
    .uuid()
    .safeParse((await context.params).sampleId);
  if (!id.success)
    return NextResponse.json({ detail: "Sample not found" }, { status: 404 });
  try {
    return NextResponse.json(await deleteSample(id.data));
  } catch (error) {
    return sampleApiError(error);
  }
}
