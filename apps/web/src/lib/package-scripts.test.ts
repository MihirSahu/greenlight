import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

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

  it("produces the standalone server consumed by Docker and local start", () => {
    expect(nextConfig).toContain('output: "standalone"');
  });
});
