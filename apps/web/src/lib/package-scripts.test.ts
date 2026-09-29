import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import { resolveConfiguredWorkRoot } from "./work-root-config";

const packageJson = JSON.parse(
  readFileSync(new URL("../../package.json", import.meta.url), "utf8"),
) as { scripts: Record<string, string> };
const nextConfig = readFileSync(
  new URL("../../next.config.ts", import.meta.url),
  "utf8",
);
const standaloneLauncher = readFileSync(
  new URL("../../scripts/start-standalone.mjs", import.meta.url),
  "utf8",
);
const rootPackageJson = JSON.parse(
  readFileSync(new URL("../../../../package.json", import.meta.url), "utf8"),
) as { scripts: Record<string, string> };
const workflowBridgePackageJson = JSON.parse(
  readFileSync(
    new URL(
      "../../../../tooling/workflow-bridge/package.json",
      import.meta.url,
    ),
    "utf8",
  ),
) as { scripts: Record<string, string> };

describe("web server binding", () => {
  it("binds the dev server to loopback", () => {
    expect(packageJson.scripts.dev).toContain("--hostname 127.0.0.1");
  });

  it("binds the local standalone server to loopback", () => {
    expect(packageJson.scripts.start).toContain("start-standalone.mjs");
    expect(standaloneLauncher).toContain(
      'process.env.HOSTNAME ||= "127.0.0.1"',
    );
  });

  it("resolves the local standalone artifact root from the repository", () => {
    expect(standaloneLauncher).toContain(
      'resolve(import.meta.dirname, "../../..", "work")',
    );
  });

  it("produces the standalone server consumed by Docker and local start", () => {
    expect(nextConfig).toContain('output: "standalone"');
  });
});

describe("native Python commands", () => {
  it("uses the POSIX virtual environment for the golden-media evaluator", () => {
    expect(rootPackageJson.scripts["eval:golden"]).toContain(
      ".venv/bin/python",
    );
  });

  it("uses the POSIX virtual environment for every workflow command", () => {
    for (const command of Object.values(workflowBridgePackageJson.scripts)) {
      expect(command).toContain(".venv/bin/python");
      expect(command).not.toContain("\\\\");
    }
  });
});

describe("work root configuration", () => {
  const repositoryRoot = "/srv/greenlight";

  it("resolves the default and relative paths from the repository root", () => {
    expect(resolveConfiguredWorkRoot(repositoryRoot, undefined)).toBe(
      "/srv/greenlight/work",
    );
    expect(resolveConfiguredWorkRoot(repositoryRoot, "./artifacts")).toBe(
      "/srv/greenlight/artifacts",
    );
  });

  it("preserves absolute paths", () => {
    expect(resolveConfiguredWorkRoot(repositoryRoot, "/data/work")).toBe(
      "/data/work",
    );
  });

  it("preserves an empty path for schema validation", () => {
    expect(resolveConfiguredWorkRoot(repositoryRoot, "")).toBe("");
  });
});
