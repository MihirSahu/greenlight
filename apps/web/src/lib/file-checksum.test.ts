import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";

import { afterEach, describe, expect, it } from "vitest";

import { sha256File } from "./file-checksum";

const temporaryDirectories: string[] = [];

afterEach(async () => {
  await Promise.all(
    temporaryDirectories
      .splice(0)
      .map((directory) => rm(directory, { force: true, recursive: true })),
  );
});

describe("file checksums", () => {
  it("hashes the bytes currently stored in an artifact", async () => {
    const directory = await mkdtemp(
      path.join(tmpdir(), "greenlight-checksum-"),
    );
    temporaryDirectories.push(directory);
    const file = path.join(directory, "preview.mp4");
    await writeFile(file, "reviewed preview");

    await expect(sha256File(file)).resolves.toBe(
      "52b10780853ae9e124e5f5986b3b95439f6fbb55cf2bf3e0c911e65c8d078ae0",
    );
  });
});
