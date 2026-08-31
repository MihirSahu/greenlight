import { Activity, BarChart3, Clock3, Eye } from "lucide-react";

import { AnalyticsSyncButton } from "@/components/analytics-sync-button";
import {
  EmptyState,
  PageHeader,
  SectionLabel,
  fileName,
  formatDate,
} from "@/components/dashboard-primitives";
import {
  latestAnalytics,
  previousAnalytics,
  summarizeAnalytics,
} from "@/lib/analytics-metrics";
import { listAnalyticsClips } from "@/lib/analytics-repository";
import { getYouTubeConnection } from "@/lib/workflow-client";

export const dynamic = "force-dynamic";

export default async function AnalyticsPage() {
  let error: string | null = null;
  let connectionError: string | null = null;
  const [clips, connection] = await Promise.all([
    listAnalyticsClips().catch((cause: unknown) => {
      error =
        cause instanceof Error ? cause.message : "Analytics are unavailable";
      return [];
    }),
    getYouTubeConnection().catch((cause: unknown) => {
      connectionError =
        cause instanceof Error
          ? cause.message
          : "The workflow service is unavailable";
      return null;
    }),
  ]);
  const summary = summarizeAnalytics(clips);

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PageHeader
        actions={
          <AnalyticsSyncButton
            analyticsReady={connection?.analyticsReady ?? false}
            configured={connection?.configured ?? false}
            connected={connection?.connected ?? false}
            connectionAvailable={connectionError === null}
            publishedClips={clips.length}
          />
        }
        eyebrow={`${clips.length} published clips · ${summary.trackedClips} tracked`}
        title="Analytics"
      />
      <section className="space-y-6 px-5 py-7 md:px-12">
        {error ? (
          <p className="rounded border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
            {error}
          </p>
        ) : null}
        {connectionError ? (
          <p className="rounded border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
            YouTube status is unavailable: {connectionError}
          </p>
        ) : null}
        {connection?.configured &&
        connection.connected &&
        !connection.analyticsReady &&
        clips.length > 0 ? (
          <p className="rounded border border-[#e5a84b]/30 bg-[#e5a84b]/5 p-4 text-sm text-[#e5a84b]">
            Reconnect YouTube once to grant read-only analytics access.
          </p>
        ) : null}

        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <MetricCard
            detail={
              summary.historicalClips > 0
                ? `${signed(summary.viewDelta)} since previous sync`
                : "No previous snapshot"
            }
            icon={<Eye size={18} />}
            label="Views"
            value={compact(summary.totalViews)}
          />
          <MetricCard
            detail="Across latest snapshots"
            icon={<Clock3 size={18} />}
            label="Watch time"
            value={`${compact(summary.totalWatchMinutes / 60)}h`}
          />
          <MetricCard
            detail="Likes, comments, shares"
            icon={<Activity size={18} />}
            label="Engagements"
            value={compact(summary.totalEngagements)}
          />
          <MetricCard
            detail={`Last sync ${formatDate(summary.lastRetrievedAt)}`}
            icon={<BarChart3 size={18} />}
            label="Average viewed"
            value={percentage(summary.averageViewPercentage)}
          />
        </div>

        <section className="rounded-lg border border-[#2b303b]">
          <div className="flex items-center justify-between border-b border-[#2b303b] px-6 py-5">
            <SectionLabel>Clip performance</SectionLabel>
            <span className="text-xs text-[#777f8d]">
              Newest publication first
            </span>
          </div>
          {clips.length === 0 && !error ? (
            <div className="p-6">
              <EmptyState>Published clips will appear here.</EmptyState>
            </div>
          ) : (
            <div className="divide-y divide-[#2b303b]">
              {clips.map((clip) => {
                const latest = latestAnalytics(clip);
                const previous = previousAnalytics(clip);
                const viewDelta =
                  latest && previous
                    ? latest.metrics.views - previous.metrics.views
                    : null;
                return (
                  <article
                    className="grid gap-5 px-6 py-5 xl:grid-cols-[minmax(240px,1.6fr)_repeat(6,minmax(82px,0.55fr))] xl:items-center"
                    key={clip.uploadId}
                  >
                    <div className="min-w-0">
                      <a
                        className="truncate text-[15px] font-bold text-white hover:text-[#5f82ff]"
                        href={`https://www.youtube.com/watch?v=${clip.videoId}`}
                        rel="noreferrer"
                        target="_blank"
                      >
                        {clip.title}
                      </a>
                      <p className="mt-1 truncate text-xs text-[#777f8d]">
                        {fileName(clip.sourcePath)} ·{" "}
                        {formatDate(clip.publishedAt)}
                      </p>
                      <p className="mt-2 line-clamp-2 text-xs leading-5 text-[#9aa1ae]">
                        {clip.selectionReason}
                      </p>
                      <div className="mt-3 flex flex-wrap gap-1.5">
                        {clip.topicalTags.slice(0, 4).map((tag) => (
                          <span
                            className="rounded bg-[#141720] px-2 py-1 text-[10px] text-[#9aa1ae]"
                            key={tag}
                          >
                            {tag}
                          </span>
                        ))}
                        <span className="rounded bg-[#141720] px-2 py-1 text-[10px] text-[#9aa1ae]">
                          {clip.framingMode.replaceAll("_", " ")}
                        </span>
                      </div>
                    </div>
                    <ClipMetric
                      label="Views"
                      value={latest ? compact(latest.metrics.views) : "—"}
                    />
                    <ClipMetric
                      label="Since last"
                      value={viewDelta === null ? "—" : signed(viewDelta)}
                    />
                    <ClipMetric
                      label="Engaged"
                      value={
                        latest ? compact(latest.metrics.engagedViews) : "—"
                      }
                    />
                    <ClipMetric
                      label="Watch time"
                      value={
                        latest
                          ? `${compact(latest.metrics.estimatedMinutesWatched)}m`
                          : "—"
                      }
                    />
                    <ClipMetric
                      label="Average viewed"
                      value={
                        latest
                          ? percentage(latest.metrics.averageViewPercentage)
                          : "—"
                      }
                    />
                    <p className="text-[11px] text-[#777f8d] xl:text-right">
                      {latest
                        ? formatDate(latest.retrievedAt)
                        : "Not synchronized"}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
        </section>
      </section>
    </main>
  );
}

function MetricCard({
  detail,
  icon,
  label,
  value,
}: {
  detail: string;
  icon: React.ReactNode;
  label: string;
  value: string;
}) {
  return (
    <div className="rounded-lg border border-[#2b303b] p-5">
      <div className="flex items-center justify-between text-[#9aa1ae]">
        <SectionLabel>{label}</SectionLabel>
        {icon}
      </div>
      <p className="mt-5 text-4xl font-black tracking-[-0.05em] text-white">
        {value}
      </p>
      <p className="mt-2 text-xs text-[#777f8d]">{detail}</p>
    </div>
  );
}

function ClipMetric({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-[10px] font-bold tracking-[0.08em] text-[#777f8d] uppercase">
        {label}
      </p>
      <p className="mt-1 text-sm font-bold text-white">{value}</p>
    </div>
  );
}

function compact(value: number) {
  return new Intl.NumberFormat("en", {
    maximumFractionDigits: 1,
    notation: "compact",
  }).format(value);
}

function percentage(value: number | null) {
  return value === null ? "—" : `${value.toFixed(1)}%`;
}

function signed(value: number) {
  const formatted = compact(Math.abs(value));
  return value > 0 ? `+${formatted}` : value < 0 ? `−${formatted}` : "0";
}
