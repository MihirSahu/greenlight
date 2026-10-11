import { PageHeader } from "@/components/dashboard-primitives";
import { SampleStudio } from "@/components/sample-studio";
import { getProcessingConfigurationWithDefaults } from "@/lib/settings-repository";
import { listSamples, listSourcePage } from "@/lib/workflow-client";

export const dynamic = "force-dynamic";

export default async function SamplesPage() {
  try {
    const [settings, sources, samples] = await Promise.all([
      getProcessingConfigurationWithDefaults(),
      listSourcePage(),
      listSamples(),
    ]);
    return (
      <main className="min-h-[calc(100vh-88px)]">
        <PageHeader
          eyebrow="Try settings without changing your defaults"
          title="Sample clip"
        />
        <SampleStudio
          initialConfiguration={settings.configuration}
          initialRevision={settings.revision}
          defaultLocalModel={settings.defaultLocalModel}
          initialSources={sources.items}
          totalSources={sources.total}
          initialSamples={samples.items}
        />
      </main>
    );
  } catch (error) {
    return (
      <main>
        <PageHeader title="Sample clip" />
        <p className="m-5 rounded-lg border border-[#f05b70]/30 p-4 text-sm text-[#f05b70] md:mx-12">
          {error instanceof Error ? error.message : "Samples are unavailable"}
        </p>
      </main>
    );
  }
}
