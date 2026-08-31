import "server-only";

import { z } from "zod";

import { environmentValue } from "@greenlight/database";

const environmentSchema = z.object({
  DATABASE_URL: z
    .string()
    .min(1)
    .default("postgresql://greenlight:greenlight@127.0.0.1:5432/greenlight"),
  WORKFLOW_SERVICE_URL: z.url().default("http://127.0.0.1:8000"),
  WORKFLOW_SERVICE_TOKEN: z.string().default(""),
  WORK_ROOT: z.string().min(1).default("C:/Media/greenlight/work"),
});

export const environment = environmentSchema.parse({
  DATABASE_URL: environmentValue("DATABASE_URL"),
  WORKFLOW_SERVICE_URL: process.env.WORKFLOW_SERVICE_URL,
  WORKFLOW_SERVICE_TOKEN: environmentValue("WORKFLOW_SERVICE_TOKEN"),
  WORK_ROOT: process.env.WORK_ROOT,
});
