import { isAbsolute, resolve } from "node:path";

export function resolveConfiguredWorkRoot(
  repositoryRoot: string,
  configuredWorkRoot: string | undefined,
) {
  if (configuredWorkRoot === undefined) {
    return resolve(repositoryRoot, "work");
  }
  if (configuredWorkRoot.length === 0 || isAbsolute(configuredWorkRoot)) {
    return configuredWorkRoot;
  }
  return resolve(repositoryRoot, configuredWorkRoot);
}
