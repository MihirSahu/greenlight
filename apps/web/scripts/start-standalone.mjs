import { resolve } from "node:path";

process.env.HOSTNAME ||= "127.0.0.1";
process.env.PORT ||= "3000";
process.env.WORK_ROOT ||= resolve(import.meta.dirname, "../../..", "work");

await import("../.next/standalone/apps/web/server.js");
