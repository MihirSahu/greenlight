import { readFileSync } from "node:fs";

export function environmentValue(name: string, fallback: string): string;
export function environmentValue(name: string): string | undefined;
export function environmentValue(
  name: string,
  fallback?: string,
): string | undefined {
  const direct = process.env[name]?.trim();
  if (direct) return direct;
  const filePath = process.env[`${name}_FILE`]?.trim();
  if (!filePath) return fallback;
  const value = readFileSync(filePath, "utf8").trim();
  if (!value) throw new Error(`${name}_FILE cannot be empty`);
  return value;
}
