import Link from "next/link";
import { notFound } from "next/navigation";
import { z } from "zod";

import {
  PageHeader,
  SectionLabel,
  StatusPill,
  fileName,
  formatBytes,
  formatDate,
} from "@/components/dashboard-primitives";
import { WorkflowActions } from "@/components/workflow-actions";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  getSource,
  listSourceWorkflowRuns,
  WorkflowServiceError,
} from "@/lib/workflow-client";

export const dynamic = "force-dynamic";

const nodes = [
  "Prober",
  "Transcriber",
  "Analyzer",
  "Previewer",
  "Finalizer",
  "Publisher",
];
const sourceIdSchema = z.string().uuid();

export default async function SourceDetailPage({
  params,
}: {
  params: Promise<{ sourceId: string }>;
}) {
  const parsedSourceId = sourceIdSchema.safeParse((await params).sourceId);
  if (!parsedSourceId.success) notFound();
  const sourceId = parsedSourceId.data;
  let source;
  let runs;
  try {
    [source, runs] = await Promise.all([
      getSource(sourceId),
      listSourceWorkflowRuns(sourceId),
    ]);
  } catch (error) {
    if (error instanceof WorkflowServiceError && error.status === 404)
      notFound();
    throw error;
  }
  const run = runs[0];
  const metadata = source.technicalMetadata;
  const video = (metadata.video ?? {}) as Record<string, unknown>;
  const currentIndex = run
    ? nodes.findIndex(
        (node) => node.toLowerCase() === run.currentNode?.toLowerCase(),
      )
    : -1;

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PageHeader
        actions={
          run ? (
            <>
              <WorkflowActions run={run} />
              <Link
                className={cn(
                  buttonVariants({ variant: "secondary" }),
                  "self-center",
                )}
                href={
                  run.status === "waiting_for_review"
                    ? `/reviews/${run.id}`
                    : "/reviews"
                }
              >
                Open artifacts
              </Link>
            </>
          ) : undefined
        }
        eyebrow={`Source / ${source.id.slice(0, 4)} · ${fileName(source.originalPath)} · registered ${formatDate(source.createdAt)}`}
        title="Source details"
      />
      <section className="px-5 py-6 md:px-12">
        <div className="flex flex-wrap gap-x-7 gap-y-2 text-sm text-[#9aa1ae]">
          <span>{formatBytes(source.fileSizeBytes)}</span>
          {video.width && video.height ? (
            <span>
              {String(video.width)}×{String(video.height)}
            </span>
          ) : null}
          {video.codec ? (
            <span>{String(video.codec).toUpperCase()}</span>
          ) : null}
          <span>{source.contentHash.slice(0, 16)}</span>
        </div>
      </section>
      <SectionLabel className="px-5 pb-3 md:px-12">
        Workflow pipeline
      </SectionLabel>
      <section className="grid gap-px bg-[#2b303b] border-y border-[#2b303b] md:grid-cols-3 xl:grid-cols-6">
        {nodes.map((node, index) => {
          const complete = run?.status === "completed" || index < currentIndex;
          const current = index === currentIndex;
          return (
            <div className="min-h-32 bg-[#090a0e] px-5 py-5 md:px-6" key={node}>
              <span className="text-xs font-bold text-[#5f6673]">
                0{index + 1}
              </span>
              <p className="mt-7 text-base font-bold text-white">{node}</p>
              <p
                className={cn(
                  "mt-2 text-xs font-bold uppercase",
                  complete
                    ? "text-[#2bb489]"
                    : current
                      ? "text-[#5f82ff]"
                      : "text-[#6f7683]",
                )}
              >
                {complete ? "Complete" : current ? "Active" : "Waiting"}
              </p>
            </div>
          );
        })}
      </section>
      <section className="grid gap-6 px-5 py-8 md:px-12 lg:grid-cols-[minmax(0,1.4fr)_minmax(280px,0.6fr)]">
        <div className="rounded-lg border border-[#2b303b] p-6">
          <SectionLabel>Workflow runs</SectionLabel>
          <div className="mt-4 divide-y divide-[#2b303b]">
            {runs.map((item) => (
              <div
                className="flex flex-col gap-3 py-4 sm:flex-row sm:items-center sm:justify-between"
                key={item.id}
              >
                <div>
                  <p className="font-mono text-xs text-[#777f8d]">{item.id}</p>
                  <p className="mt-1 text-sm text-[#c4cad5]">
                    {item.currentNode ?? "Awaiting execution"} · requested{" "}
                    {formatDate(item.requestedAt)}
                  </p>
                </div>
                <StatusPill status={item.status} />
              </div>
            ))}
            {runs.length === 0 ? (
              <p className="py-10 text-sm text-[#777f8d]">
                This source has no workflow run.
              </p>
            ) : null}
          </div>
        </div>
        <div className="rounded-lg bg-[#141720] p-6">
          <SectionLabel>Source facts</SectionLabel>
          <dl className="mt-5 space-y-4 text-sm">
            <Fact label="Status" value={source.status} />
            <Fact label="Modified" value={formatDate(source.modifiedAt)} />
            <Fact label="Run count" value={String(source.workflowRunCount)} />
            <Fact
              label="Config revision"
              value={run ? String(run.configRevision) : "—"}
            />
          </dl>
        </div>
      </section>
    </main>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-[#2b303b] pb-3">
      <dt className="text-[#9aa1ae]">{label}</dt>
      <dd className="text-right font-bold text-white">{value}</dd>
    </div>
  );
}
