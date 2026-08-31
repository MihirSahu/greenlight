import "server-only";

import { realpath, stat } from "node:fs/promises";
import path from "node:path";

import { artifacts } from "@greenlight/database";
import { and, eq, inArray } from "drizzle-orm";

import { database } from "./database";
import { environment } from "./env";
import { parseByteRange } from "./byte-range";
import { sha256File } from "./file-checksum";

export { parseByteRange };

export async function getStreamableArtifact(artifactId: string) {
  const [artifact] = await database.db
    .select({
      id: artifacts.id,
      path: artifacts.path,
      checksum: artifacts.checksum,
      type: artifacts.artifactType,
    })
    .from(artifacts)
    .where(
      and(
        eq(artifacts.id, artifactId),
        eq(artifacts.retained, true),
        inArray(artifacts.artifactType, ["preview_video", "final_video"]),
      ),
    )
    .limit(1);
  if (!artifact) return null;

  const root = await realpath(path.resolve(environment.WORK_ROOT));
  const resolved = await realpath(path.resolve(root, artifact.path));
  if (!isWithinRoot(root, resolved)) return null;
  const details = await stat(resolved);
  if (!details.isFile()) return null;
  return { ...artifact, resolved, size: details.size };
}

export async function artifactMatchesChecksum(
  artifactId: string,
  expectedChecksum: string,
): Promise<boolean> {
  const artifact = await getStreamableArtifact(artifactId);
  if (!artifact || artifact.checksum !== expectedChecksum) return false;
  return (await sha256File(artifact.resolved)) === expectedChecksum;
}

function isWithinRoot(root: string, candidate: string): boolean {
  const relative = path.relative(root, candidate);
  return (
    relative === "" ||
    (!relative.startsWith("..") && !path.isAbsolute(relative))
  );
}
