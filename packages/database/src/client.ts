import { drizzle } from "drizzle-orm/postgres-js";
import postgres from "postgres";

import * as schema from "./schema";
import { environmentValue } from "./environment";

export function createDatabase(databaseUrl = environmentValue("DATABASE_URL")) {
  if (!databaseUrl) {
    throw new Error("DATABASE_URL is required");
  }

  const client = postgres(databaseUrl, {
    max: 5,
    prepare: false,
  });

  return {
    db: drizzle(client, { schema }),
    close: () => client.end(),
  };
}
