import Link from "next/link";

import type { Health, Source, WorkflowRun } from "@greenlight/contracts";

import {
  EmptyState,
  PageHeader,
  SectionLabel,
  StatusPill,
  fileName,
  formatDate,
} from "@/components/dashboard-primitives";
import { ScanSourcesButton } from "@/components/source-controls";
import { GlobalPauseControl } from "@/components/global-pause-control";
import { WorkflowActions } from "@/components/workflow-actions";
import { Button, buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { getProcessingConfiguration } from "@/lib/settings-repository";
import {
  getSource,
  getWorkflowControl,
  getWorkflowHealth,
  listOpenWorkflowRuns,
  listSourcePage,
  listWorkflowRunPage,
} from "@/lib/workflow-client";

export const dynamic = "force-dynamic";

const stages = [
  "Prober",
  "Transcriber",
  "Analyzer",
  "Previewer",
  "Finalizer",
  "Publisher",
];

const activeRunStatusPriority = [
  "running",
  "user_action_required",
  "paused",
  "runnable",
] satisfies WorkflowRun["status"][];

function selectDashboardRun(runs: WorkflowRun[]) {
  for (const status of activeRunStatusPriority) {
    const run = runs.find((candidate) => candidate.status === status);
    if (run) return run;
  }
  return undefined;
}

async function loadDashboard(): Promise<{
  health: Health | null;
  sources: Source[];
  runs: WorkflowRun[];
  totalRuns: number;
  hardCeiling: number;
  globalPaused: boolean;
  error: string | null;
}> {
  try {
    const [health, control, sourcePage, runPage, openRuns, settings] =
      await Promise.all([
        getWorkflowHealth(),
        getWorkflowControl(),
        listSourcePage({ limit: 1, status: "registered" }),
        listWorkflowRunPage(),
        listOpenWorkflowRuns(),
        getProcessingConfiguration(),
      ]);
    const activeRun = selectDashboardRun(openRuns);
    const sources = sourcePage.items;
    if (
      activeRun &&
      !sources.some((source) => source.id === activeRun.sourceId)
    ) {
      sources.unshift(await getSource(activeRun.sourceId));
    }

    return {
      health,
      sources,
      runs: openRuns,
      totalRuns: runPage.total,
      hardCeiling: settings.configuration.selection.hardCeiling,
      globalPaused: control.processingPaused,
      error: null,
    };
  } catch (error) {
    return {
      health: null,
      sources: [],
      runs: [],
      totalRuns: 0,
      hardCeiling: 0,
      globalPaused: false,
      error:
        error instanceof Error ? error.message : "Workflow service unavailable",
    };
  }
}

function progressFor(run: WorkflowRun | undefined) {
  if (!run) return 0;
  if (run.status === "completed") return 100;
  const index = stages.findIndex(
    (stage) => stage.toLowerCase() === run.currentNode?.toLowerCase(),
  );
  return index < 0 ? 5 : [12, 38, 58, 74, 86, 95][index]!;
}

export default async function Home() {
  const { health, sources, runs, totalRuns, hardCeiling, globalPaused, error } =
    await loadDashboard();
  const activeRun = selectDashboardRun(runs);
  const activeSource = sources.find(
    (source) => source.id === activeRun?.sourceId,
  );
  const nextSource = sources.find(
    (source) =>
      source.status === "registered" && source.id !== activeSource?.id,
  );
  const reviewRuns = runs.filter((run) => run.status === "waiting_for_review");
  const volumeNeedsAttention =
    activeRun?.requiredAction === "confirm_candidate_volume";
  const volumeUnavailable = error !== null;
  const progress = progressFor(activeRun);
  const stageIndex = activeRun
    ? Math.max(
        0,
        stages.findIndex(
          (stage) =>
            stage.toLowerCase() === activeRun.currentNode?.toLowerCase(),
        ),
      )
    : -1;

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PageHeader
        actions={
          <>
            <GlobalPauseControl initialPaused={globalPaused} />
            <ScanSourcesButton
              disabled={health?.status !== "ok" || globalPaused}
            />
          </>
        }
        eyebrow={`${health?.status === "ok" ? "Workflow ready" : "Workflow unavailable"} · ${totalRuns} total runs`}
        title="Operations"
      />

      {error ? (
        <div className="mx-5 mt-6 rounded-lg border border-[#f05b70]/30 bg-[#f05b70]/5 p-4 text-sm text-[#f05b70] md:mx-12">
          {error}
        </div>
      ) : null}

      <section className="flex flex-col gap-6 px-5 pb-11 pt-7 md:px-12 lg:flex-row">
        <div className="flex min-h-[510px] min-w-0 flex-1 flex-col overflow-hidden rounded-lg bg-[#141720]">
          {activeRun && activeSource ? (
            <>
              <div className="flex flex-col gap-5 px-6 pb-5 pt-7 md:flex-row md:items-start md:justify-between md:px-8">
                <div className="min-w-0">
                  <SectionLabel className="text-[#a9b7db]">
                    Active source · {activeRun.currentNode ?? "queued"}
                  </SectionLabel>
                  <Link
                    className="mt-2 block truncate text-2xl font-bold tracking-[-0.025em] text-white hover:text-[#b9c7ff] md:text-[28px] md:leading-[34px]"
                    href={`/sources/${activeSource.id}`}
                  >
                    {fileName(activeSource.originalPath)}
                  </Link>
                  <p className="mt-2 text-sm text-[#a8adb8]">
                    Requested {formatDate(activeRun.requestedAt)} · attempt{" "}
                    {activeRun.attemptCount}
                  </p>
                </div>
                <StatusPill status={activeRun.status} />
              </div>
              <div className="flex flex-1 flex-col justify-center gap-6 px-6 py-6 md:px-8">
                <div className="flex items-baseline gap-3">
                  <strong className="text-6xl font-black tracking-[-0.06em] text-white md:text-7xl">
                    {progress}%
                  </strong>
                  <span className="text-[15px] text-[#a8adb8]">
                    pipeline progress
                  </span>
                </div>
                <div className="h-1.5 overflow-hidden rounded-full bg-[#2b303b]">
                  <div
                    className="h-full rounded-full bg-[#5f82ff]"
                    style={{ width: `${progress}%` }}
                  />
                </div>
                <ol className="grid grid-cols-3 gap-3 md:grid-cols-6">
                  {stages.map((stage, index) => (
                    <li
                      className={cn(
                        "text-[11px] font-bold tracking-[0.08em] uppercase",
                        index <= stageIndex ? "text-white" : "text-[#6f7683]",
                      )}
                      key={stage}
                    >
                      {stage}
                    </li>
                  ))}
                </ol>
                {activeRun.error ? (
                  <p className="text-sm text-[#f05b70]">{activeRun.error}</p>
                ) : null}
              </div>
              <div className="grid border-t border-[#303544] sm:grid-cols-3">
                <Metric
                  label="Elapsed"
                  value={
                    activeRun.startedAt
                      ? elapsed(activeRun.startedAt)
                      : "Queued"
                  }
                />
                <Metric label="Graph" value={activeRun.graphVersion} />
                <div className="flex items-center justify-between gap-3 px-8 py-5">
                  <div>
                    <SectionLabel>Current node</SectionLabel>
                    <p className="mt-1 text-lg font-bold text-white">
                      {activeRun.currentNode ?? "Awaiting execution"}
                    </p>
                  </div>
                  <WorkflowActions run={activeRun} />
                </div>
              </div>
            </>
          ) : (
            <div className="m-6 flex flex-1 items-center justify-center md:m-8">
              <EmptyState>
                No active workflow. Start a registered source from the Sources
                page.
              </EmptyState>
            </div>
          )}
        </div>

        <aside className="flex w-full shrink-0 flex-col gap-[18px] lg:w-[360px]">
          <Link
            className="rounded-lg bg-[#141720] p-6 transition hover:bg-[#1a1e28]"
            href="/reviews"
          >
            <div className="flex items-center justify-between">
              <SectionLabel>Ready for review</SectionLabel>
              <span className="text-xs font-bold text-[#5f82ff]">OPEN →</span>
            </div>
            <div className="mt-5 flex items-end justify-between gap-5">
              <strong className="text-[56px] leading-[52px] font-black tracking-[-0.06em]">
                {String(reviewRuns.length).padStart(2, "0")}
              </strong>
              <span className="w-36 text-sm leading-5 text-[#aab1bf]">
                workflow{reviewRuns.length === 1 ? "" : "s"} waiting for
                decisions
              </span>
            </div>
          </Link>
          <div className="rounded-lg border border-[#2b303b] px-6 py-5">
            <div className="flex items-center justify-between">
              <SectionLabel>Volume guard</SectionLabel>
              <span
                className={cn(
                  "text-[13px] font-bold",
                  volumeUnavailable || volumeNeedsAttention
                    ? "text-[#f05b70]"
                    : "text-[#2bb489]",
                )}
              >
                {volumeUnavailable
                  ? "UNAVAILABLE"
                  : volumeNeedsAttention
                    ? "ACTION REQUIRED"
                    : "HEALTHY"}
              </span>
            </div>
            <div className="mt-4 flex items-baseline justify-between">
              <strong className="text-3xl font-black tracking-[-0.04em]">
                {volumeUnavailable ? "—" : hardCeiling}
              </strong>
              <span className="text-[13px] text-[#9aa1ae]">
                default clip ceiling
              </span>
            </div>
            <div className="mt-4 h-1.5 rounded-full bg-[#141720]">
              <div
                className={cn(
                  "h-full w-full rounded-full",
                  volumeUnavailable || volumeNeedsAttention
                    ? "bg-[#f05b70]"
                    : "bg-[#2bb489]",
                )}
              />
            </div>
            <p className="mt-3 text-xs leading-5 text-[#9aa1ae]">
              {volumeUnavailable
                ? "The guard state could not be loaded."
                : volumeNeedsAttention
                  ? "The workflow is paused for volume confirmation."
                  : "No volume confirmation is pending."}
            </p>
          </div>
          <div className="flex min-h-48 flex-1 flex-col rounded-lg border border-[#2b303b] px-6 py-5">
            <SectionLabel>Next registered source</SectionLabel>
            {nextSource ? (
              <Link
                className="mt-5 flex items-center gap-4"
                href={`/sources/${nextSource.id}`}
              >
                <span className="flex size-[54px] shrink-0 items-center justify-center rounded bg-[#5f82ff] text-xl text-white">
                  ▶
                </span>
                <span className="min-w-0">
                  <strong className="block truncate text-[15px]">
                    {fileName(nextSource.originalPath)}
                  </strong>
                  <span className="mt-1 block text-[13px] text-[#9aa1ae]">
                    awaiting workflow start
                  </span>
                </span>
              </Link>
            ) : (
              <p className="mt-5 text-sm text-[#777f8d]">
                No registered source is waiting.
              </p>
            )}
            <Link
              className={cn(
                buttonVariants({ variant: "outline", size: "sm" }),
                "mt-auto w-fit",
              )}
              href="/sources"
            >
              View all sources
            </Link>
          </div>
        </aside>
      </section>
    </main>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="border-b border-[#303544] px-8 py-5 sm:border-b-0 sm:border-r">
      <SectionLabel>{label}</SectionLabel>
      <p className="mt-1 text-lg font-bold text-white">{value}</p>
    </div>
  );
}

function elapsed(start: string) {
  const seconds = Math.max(
    0,
    Math.floor((Date.now() - new Date(start).getTime()) / 1_000),
  );
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${seconds % 60}s`;
}
