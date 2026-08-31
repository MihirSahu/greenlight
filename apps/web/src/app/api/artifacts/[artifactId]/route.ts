import { createReadStream } from "node:fs";
import { Readable } from "node:stream";

import { NextResponse } from "next/server";
import { z } from "zod";

import { getStreamableArtifact, parseByteRange } from "@/lib/artifact-files";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const artifactIdSchema = z.string().uuid();

export async function GET(
  request: Request,
  context: { params: Promise<{ artifactId: string }> },
) {
  const parsedId = artifactIdSchema.safeParse(
    (await context.params).artifactId,
  );
  if (!parsedId.success) {
    return NextResponse.json({ detail: "Artifact not found" }, { status: 404 });
  }
  try {
    const artifact = await getStreamableArtifact(parsedId.data);
    if (!artifact) {
      return NextResponse.json(
        { detail: "Artifact not found" },
        { status: 404 },
      );
    }
    const range = parseByteRange(request.headers.get("range"), artifact.size);
    if (range === null) {
      return new Response(null, {
        status: 416,
        headers: { "content-range": `bytes */${artifact.size}` },
      });
    }
    const start = range?.start ?? 0;
    const end = range?.end ?? artifact.size - 1;
    const stream = createReadStream(artifact.resolved, { start, end });
    return new Response(Readable.toWeb(stream) as ReadableStream, {
      status: range ? 206 : 200,
      headers: {
        "accept-ranges": "bytes",
        "cache-control": "private, no-store",
        "content-length": String(end - start + 1),
        "content-type": "video/mp4",
        ...(range
          ? { "content-range": `bytes ${start}-${end}/${artifact.size}` }
          : {}),
      },
    });
  } catch {
    return NextResponse.json(
      { detail: "Artifact unavailable" },
      { status: 404 },
    );
  }
}
