import Link from "next/link";

import {
  PageHeader,
  SectionLabel,
  StatusPill,
  fileName,
  formatDate,
} from "@/components/dashboard-primitives";
import { EmptyState } from "@/components/dashboard-primitives";
import { listReviewRuns } from "@/lib/review-repository";

export const dynamic = "force-dynamic";

export default async function ReviewsPage() {
  let error: string | null = null;
  const runs = await listReviewRuns().catch((cause: unknown) => {
    error =
      cause instanceof Error ? cause.message : "Review data is unavailable";
    return [];
  });
  const pending = runs.reduce((total, run) => total + run.pendingCount, 0);

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PageHeader
        eyebrow={`${pending} clips pending · ${runs.length} review runs`}
        title="Clip review"
      />
      <section className="px-5 py-7 md:px-12">
        {error ? (
          <p className="mb-6 rounded-lg border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
            {error}
          </p>
        ) : null}
        <div className="divide-y divide-[#2b303b] border-y border-[#2b303b]">
          {runs.map((run) => (
            <Link
              className="grid gap-5 px-1 py-6 transition hover:bg-[#141720] sm:px-5 lg:grid-cols-[minmax(0,1.7fr)_120px_120px_170px] lg:items-center"
              href={`/reviews/${run.id}`}
              key={run.id}
            >
              <div className="min-w-0">
                <SectionLabel>
                  {run.id.slice(0, 8)} · {run.currentNode ?? "queued"}
                </SectionLabel>
                <h2 className="mt-2 truncate text-xl font-bold text-white">
                  {fileName(run.sourcePath)}
                </h2>
                <p className="mt-2 text-xs text-[#777f8d]">
                  Requested {formatDate(run.requestedAt)}
                </p>
              </div>
              <Metric label="Candidates" value={run.candidateCount} />
              <Metric label="Pending" value={run.pendingCount} accent />
              <StatusPill className="w-fit" status={run.status} />
            </Link>
          ))}
        </div>
        {runs.length === 0 && !error ? (
          <EmptyState>No generated previews are ready for review.</EmptyState>
        ) : null}
      </section>
    </main>
  );
}

function Metric({
  label,
  value,
  accent = false,
}: {
  label: string;
  value: number;
  accent?: boolean;
}) {
  return (
    <div>
      <SectionLabel>{label}</SectionLabel>
      <p
        className={`mt-1 text-2xl font-black ${accent ? "text-[#5f82ff]" : "text-white"}`}
      >
        {String(value).padStart(2, "0")}
      </p>
    </div>
  );
}
