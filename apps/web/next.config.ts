import type { NextConfig } from "next";
import { config } from "dotenv";
import { resolve } from "node:path";

import { resolveConfiguredWorkRoot } from "./src/lib/work-root-config";

const repositoryRoot = resolve(process.cwd(), "../..");
config({ path: resolve(repositoryRoot, ".env"), quiet: true });

process.env.WORK_ROOT = resolveConfiguredWorkRoot(
  repositoryRoot,
  process.env.WORK_ROOT,
);

const nextConfig: NextConfig = {
  // Docker serves on 0.0.0.0; browsers reach it through these loopback hosts.
  // Next's dev asset checks must allow each address accepted by our host proxy.
  allowedDevOrigins: ["localhost", "127.0.0.1", "[::1]"],
  output: "standalone",
  outputFileTracingRoot: repositoryRoot,
  poweredByHeader: false,
  transpilePackages: ["@greenlight/contracts", "@greenlight/database"],
};

export default nextConfig;
