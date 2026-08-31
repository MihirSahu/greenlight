import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";

import { environmentValue } from "../src/environment";

const original = { ...process.env };
const temporaryDirectories: string[] = [];

afterEach(() => {
  process.env = { ...original };
  for (const directory of temporaryDirectories.splice(0)) {
    rmSync(directory, { force: true, recursive: true });
  }
});

describe("environmentValue", () => {
  it("loads a trimmed secret from a mounted file", () => {
    const directory = mkdtempSync(join(tmpdir(), "greenlight-secret-"));
    temporaryDirectories.push(directory);
    const path = join(directory, "database-url");
    writeFileSync(path, "postgresql://example\n", "utf8");
    delete process.env.DATABASE_URL;
    process.env.DATABASE_URL_FILE = path;

    expect(environmentValue("DATABASE_URL")).toBe("postgresql://example");
  });

  it("prefers an explicit environment value", () => {
    process.env.WORKFLOW_SERVICE_TOKEN = "direct-token";
    process.env.WORKFLOW_SERVICE_TOKEN_FILE = "missing";

    expect(environmentValue("WORKFLOW_SERVICE_TOKEN")).toBe("direct-token");
  });
});
