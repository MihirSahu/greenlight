import "server-only";

import { createDatabase } from "@greenlight/database";

import { environment } from "./env";

const globalDatabase = globalThis as typeof globalThis & {
  greenlightDatabase?: ReturnType<typeof createDatabase>;
};

export const database =
  globalDatabase.greenlightDatabase ?? createDatabase(environment.DATABASE_URL);

if (process.env.NODE_ENV !== "production") {
  globalDatabase.greenlightDatabase = database;
}
