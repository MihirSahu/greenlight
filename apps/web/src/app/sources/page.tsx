import Link from "next/link";
import { redirect } from "next/navigation";

import {
  PageHeader,
  SectionLabel,
  StatusPill,
  fileName,
  formatBytes,
  formatDate,
} from "@/components/dashboard-primitives";
import {
  ScanSourcesButton,
  DeleteSourceClipsButton,
  StartSourceButton,
} from "@/components/source-controls";
import { Button } from "@/components/ui/button";
import { getLatestConfigurationRevision } from "@/lib/settings-repository";
import { canStartSource } from "@/lib/source-workflows";
import { listSourcePage } from "@/lib/workflow-client";

export const dynamic = "force-dynamic";

const PAGE_SIZE = 50;

export default async function SourcesPage({
  searchParams,
}: {
  searchParams: Promise<{ page?: string }>;
}) {
  const requestedPage = Number((await searchParams).page ?? "1");
  const page =
    Number.isInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1;
  let error: string | null = null;
  let configurationError: string | null = null;
  const [sourcePage, configRevision] = await Promise.all([
    listSourcePage({ limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }).catch(
      (cause: unknown) => {
        error =
          cause instanceof Error ? cause.message : "Sources are unavailable";
        return { items: [], total: 0 };
      },
    ),
    getLatestConfigurationRevision().catch((cause: unknown) => {
      configurationError =
        cause instanceof Error
          ? cause.message
          : "The current configuration revision is unavailable";
      return null;
    }),
  ]);
  const sources = sourcePage.items;
  const totalPages = Math.max(1, Math.ceil(sourcePage.total / PAGE_SIZE));
  if (!error && sourcePage.total > 0 && page > totalPages)
    redirect(`/sources?page=${totalPages}`);
  const active = sources.filter(
    (source) => source.status === "processing",
  ).length;
  const waiting = sources.filter(
    (source) => source.status === "registered",
  ).length;

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PageHeader
        actions={<ScanSourcesButton disabled={Boolean(error)} />}
        eyebrow={`${sourcePage.total} registered · ${waiting} waiting on this page · ${configRevision === null ? "config unavailable" : `config r${configRevision}`}`}
        title="Sources"
      />
      <section className="grid border-b border-[#2b303b] px-5 md:grid-cols-3 md:px-12">
        <Summary
          label="Registered media"
          value={String(sourcePage.total).padStart(2, "0")}
        />
        <Summary
          label="Active on page"
          value={String(active).padStart(2, "0")}
        />
        <Summary
          label="Awaiting start on page"
          value={String(waiting).padStart(2, "0")}
        />
      </section>
      <section className="px-5 pb-10 md:px-12">
        {error ? (
          <p className="my-6 rounded-lg border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
            {error}
          </p>
        ) : null}
        {configurationError ? (
          <p className="my-6 rounded-lg border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
            New workflows cannot be started: {configurationError}
          </p>
        ) : null}
        <div className="hidden grid-cols-[minmax(0,2fr)_140px_110px_130px_150px] border-b border-[#2b303b] py-4 text-xs font-bold tracking-[0.1em] text-[#777f8d] uppercase lg:grid">
          <span>Source</span>
          <span>Status</span>
          <span>Size</span>
          <span>Registered</span>
          <span />
        </div>
        <div className="divide-y divide-[#2b303b]">
          {sources.map((source) => {
            return (
              <article
                className="grid gap-4 py-5 lg:grid-cols-[minmax(0,2fr)_140px_110px_130px_150px] lg:items-center"
                key={source.id}
              >
                <Link className="min-w-0" href={`/sources/${source.id}`}>
                  <strong className="block truncate text-[15px] text-[#f5f7fb] hover:text-[#b9c7ff]">
                    {fileName(source.originalPath)}
                  </strong>
                  <span className="mt-1 block truncate font-mono text-xs text-[#777f8d]">
                    {source.contentHash.slice(0, 12)} ·{" "}
                    {source.workflowRunCount} run
                    {source.workflowRunCount === 1 ? "" : "s"}
                  </span>
                </Link>
                <StatusPill
                  className="w-fit"
                  status={source.activeRunStatus ?? source.status}
                />
                <span className="text-sm text-[#c4cad5]">
                  {formatBytes(source.fileSizeBytes)}
                </span>
                <span className="text-xs text-[#9aa1ae]">
                  {formatDate(source.createdAt)}
                </span>
                <div className="flex flex-col items-end gap-2">
                  {canStartSource(source) ? (
                    configRevision === null ? (
                      <Button disabled size="sm" variant="outline">
                        Config unavailable
                      </Button>
                    ) : (
                      <StartSourceButton
                        label={
                          source.workflowRunCount > 0 ? "Run again" : "Start"
                        }
                        sourceId={source.id}
                      />
                    )
                  ) : (
                    <Link
                      className="text-right text-xs font-bold text-[#5f82ff]"
                      href={`/sources/${source.id}`}
                    >
                      OPEN →
                    </Link>
                  )}
                  <DeleteSourceClipsButton
                    sourceId={source.id}
                    sourceName={fileName(source.originalPath)}
                  />
                </div>
              </article>
            );
          })}
          {sourcePage.total === 0 && !error ? (
            <p className="py-20 text-center text-sm text-[#777f8d]">
              No media has been registered yet.
            </p>
          ) : null}
        </div>
        {totalPages > 1 ? (
          <nav className="flex items-center justify-between border-t border-[#2b303b] py-5 text-sm">
            {page > 1 ? (
              <Link
                className="font-bold text-[#5f82ff]"
                href={`/sources?page=${page - 1}`}
              >
                ← Previous
              </Link>
            ) : (
              <span />
            )}
            <span className="text-[#9aa1ae]">
              Page {page} of {totalPages}
            </span>
            {page < totalPages ? (
              <Link
                className="font-bold text-[#5f82ff]"
                href={`/sources?page=${page + 1}`}
              >
                Next →
              </Link>
            ) : (
              <span />
            )}
          </nav>
        ) : null}
      </section>
    </main>
  );
}

function Summary({ label, value }: { label: string; value: string }) {
  return (
    <div className="border-b border-[#2b303b] py-6 md:border-r md:border-b-0 md:px-8 md:first:pl-0 md:last:border-r-0">
      <SectionLabel>{label}</SectionLabel>
      <p className="mt-2 text-4xl font-black tracking-[-0.05em]">{value}</p>
    </div>
  );
}
