import "server-only";

import { configurationSnapshots, settings } from "@greenlight/database";
import { type ProcessingConfiguration } from "@greenlight/contracts";
import { desc, sql } from "drizzle-orm";

import { database } from "./database";
import { mergeProcessingConfiguration } from "./processing-configuration";
import { ReviewConflictError } from "./review-repository";
import { getWorkflowConfigurationDefaults } from "./workflow-client";

const SETTINGS_LOCK_KEY = 738_508_926;

export async function getLatestConfigurationRevision(): Promise<number> {
  const [snapshot] = await database.db
    .select({ revision: configurationSnapshots.revision })
    .from(configurationSnapshots)
    .orderBy(desc(configurationSnapshots.revision))
    .limit(1);
  if (!snapshot) {
    throw new Error(
      "No configuration snapshot exists; apply database migrations",
    );
  }
  return snapshot.revision;
}

export async function getProcessingConfigurationWithDefaults(): Promise<{
  revision: number;
  configuration: ProcessingConfiguration;
  defaultLocalModel: string;
}> {
  const [[snapshot], defaults] = await Promise.all([
    database.db
      .select({
        revision: configurationSnapshots.revision,
        values: configurationSnapshots.values,
      })
      .from(configurationSnapshots)
      .orderBy(desc(configurationSnapshots.revision))
      .limit(1),
    getWorkflowConfigurationDefaults(),
  ]);
  if (!snapshot) {
    throw new Error(
      "No configuration snapshot exists; apply database migrations",
    );
  }
  const values = snapshot.values;
  return {
    revision: snapshot.revision,
    configuration: mergeProcessingConfiguration(defaults, values),
    defaultLocalModel: defaults.transcription.model,
  };
}

export async function getProcessingConfiguration(): Promise<{
  revision: number;
  configuration: ProcessingConfiguration;
}> {
  const { revision, configuration } =
    await getProcessingConfigurationWithDefaults();
  return { revision, configuration };
}

export async function saveProcessingConfiguration(
  expectedRevision: number,
  configuration: ProcessingConfiguration,
) {
  return database.db.transaction(async (transaction) => {
    await transaction.execute(
      sql`select pg_advisory_xact_lock(${SETTINGS_LOCK_KEY})`,
    );
    const [latest] = await transaction
      .select({ revision: configurationSnapshots.revision })
      .from(configurationSnapshots)
      .orderBy(desc(configurationSnapshots.revision))
      .limit(1);
    const currentRevision = latest?.revision ?? 0;
    if (currentRevision !== expectedRevision) {
      throw new ReviewConflictError("Settings changed; reload before saving");
    }
    const revision = currentRevision + 1;
    await transaction.insert(configurationSnapshots).values({
      revision,
      values: configuration,
      createdBy: "operator",
    });
    await transaction
      .insert(settings)
      .values({
        key: "processing",
        value: configuration,
        revision,
        updatedBy: "operator",
        updatedAt: new Date(),
      })
      .onConflictDoUpdate({
        target: settings.key,
        set: {
          value: configuration,
          revision,
          updatedBy: "operator",
          updatedAt: new Date(),
        },
      });
    return { revision, configuration };
  });
}
