import { SettingsForm } from "@/components/settings-form";
import { ArtifactRetentionControl } from "@/components/artifact-retention-control";
import { PageHeader } from "@/components/dashboard-primitives";
import { getProcessingConfiguration } from "@/lib/settings-repository";

export const dynamic = "force-dynamic";

export default async function SettingsPage() {
  let settings;
  try {
    settings = await getProcessingConfiguration();
  } catch (error) {
    return (
      <main className="min-h-[calc(100vh-88px)]">
        <PageHeader title="Settings" />
        <p className="mx-5 mt-7 rounded-lg border border-[#f05b70]/30 p-4 text-sm text-[#f05b70] md:mx-12">
          {error instanceof Error
            ? error.message
            : "Configuration is unavailable."}
        </p>
      </main>
    );
  }
  const { revision, configuration } = settings;

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PageHeader
        eyebrow={`Configuration revision ${revision}`}
        title="Settings"
      />
      <SettingsForm
        initialConfiguration={configuration}
        initialRevision={revision}
      />
      <ArtifactRetentionControl />
    </main>
  );
}
