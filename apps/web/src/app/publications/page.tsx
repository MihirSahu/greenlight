import Link from "next/link";
import { Youtube } from "lucide-react";

import {
  PageHeader,
  SectionLabel,
  StatusPill,
  fileName,
  formatDate,
} from "@/components/dashboard-primitives";
import { listPublications } from "@/lib/publication-repository";
import { PublicationRetryButton } from "@/components/publication-retry-button";
import {
  PublicationAvailability,
  PublicationAutoRefresh,
} from "@/components/publication-availability";
import { PublicationSkipButton } from "@/components/publication-skip-button";
import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { getYouTubeConnection } from "@/lib/workflow-client";

export const dynamic = "force-dynamic";

export default async function PublicationsPage({
  searchParams,
}: {
  searchParams: Promise<{ youtube?: string; detail?: string }>;
}) {
  const notice = await searchParams;
  let error: string | null = null;
  const [publications, youtubeConnection] = await Promise.all([
    listPublications().catch((cause: unknown) => {
      error =
        cause instanceof Error
          ? cause.message
          : "Publication activity is unavailable";
      return [];
    }),
    getYouTubeConnection().catch(() => null),
  ]);
  const published = publications.filter((item) => item.status === "published");
  const activeRunStatuses = ["runnable", "running", "retryable"];
  const resolving = new Set(
    publications
      .filter(
        (item) =>
          ["user_action_required", "failed"].includes(item.status) &&
          !item.individualPublication &&
          activeRunStatuses.includes(item.runStatus),
      )
      .map((item) => item.id),
  );
  const inFlight = publications.filter(
    (item) =>
      [
        "ready",
        "awaiting_final_render",
        "uploading",
        "private_processing",
        "ready_to_publish",
        "publishing",
      ].includes(item.status) || resolving.has(item.id),
  );
  const restricted = publications.filter((item) =>
    ["restricted", "blocked_worldwide", "unavailable"].includes(
      item.availability?.status ?? "",
    ),
  );
  const needsAttention = publications.filter(
    (item) =>
      ["retryable", "user_action_required", "failed"].includes(item.status) &&
      !resolving.has(item.id),
  );

  return (
    <main className="min-h-[calc(100vh-88px)]">
      <PublicationAutoRefresh
        active={publications.some(
          (item) =>
            activeRunStatuses.includes(item.runStatus) ||
            (item.individualPublication &&
              [
                "awaiting_final_render",
                "ready",
                "uploading",
                "private_processing",
                "publishing",
                "ready_to_publish",
                "retryable",
              ].includes(item.status)),
        )}
      />
      <PageHeader
        eyebrow={`${publications.length} publication records · ${inFlight.length} in progress`}
        title="Publications"
      />
      <section className="flex flex-col gap-6 px-5 pb-10 pt-7 md:px-12 lg:flex-row">
        <div className="min-w-0 flex-1 rounded-lg border border-[#2b303b]">
          <div className="flex items-center justify-between border-b border-[#2b303b] px-6 py-5">
            <SectionLabel>Publication activity</SectionLabel>
            <span className="text-xs text-[#777f8d]">Newest first</span>
          </div>
          {error ? (
            <p className="m-5 rounded border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
              {error}
            </p>
          ) : null}
          {notice.youtube === "connected" ? (
            <p className="m-5 rounded border border-[#2bb489]/30 bg-[#2bb489]/5 p-4 text-sm text-[#2bb489]">
              YouTube channel connected.
            </p>
          ) : null}
          {notice.youtube === "error" ? (
            <p className="m-5 rounded border border-[#f05b70]/30 p-4 text-sm text-[#f05b70]">
              {notice.detail ?? "The YouTube connection failed."}
            </p>
          ) : null}
          <p className="px-6 py-4 text-xs leading-5 text-[#9aa1ae]">
            Upload status and viewing availability are tracked separately. No
            restriction reported does not guarantee playback. Copyright claims
            and strikes are not verified by this API; check YouTube Studio.
          </p>
          <div className="divide-y divide-[#2b303b]">
            {publications.map((item) => (
              <article
                className="flex flex-col gap-4 px-6 py-5 md:flex-row md:items-center md:justify-between"
                key={item.id}
              >
                <div className="min-w-0">
                  <p className="truncate text-[15px] font-bold text-white">
                    {item.title}
                  </p>
                  <p className="mt-1 truncate text-xs text-[#777f8d]">
                    {fileName(item.sourcePath)} ·{" "}
                    {formatDate(item.publishedAt ?? item.updatedAt)}
                  </p>
                  {item.youtubeVideoId ? (
                    <PublicationAvailability
                      uploadId={item.id}
                      videoId={item.youtubeVideoId}
                      availability={item.availability}
                    />
                  ) : null}
                  {resolving.has(item.id) ? (
                    <p role="status" className="mt-2 text-xs text-[#9aa1ae]">
                      Retry queued. Waiting for the publisher to report its
                      result.
                    </p>
                  ) : item.error ? (
                    <p className="mt-2 text-xs text-[#f05b70]">{item.error}</p>
                  ) : null}
                </div>
                <div className="flex shrink-0 items-center gap-3">
                  <div className="flex flex-col items-end gap-1">
                    <span className="text-[10px] text-[#777f8d]">
                      UPLOAD / PUBLICATION
                    </span>
                    <StatusPill
                      status={resolving.has(item.id) ? "retrying" : item.status}
                    />
                  </div>
                  {["user_action_required", "failed"].includes(item.status) &&
                  (item.individualPublication ||
                    (item.runStatus === "user_action_required" &&
                      item.requiredAction === "retry")) ? (
                    <>
                      <PublicationRetryButton
                        runId={item.runId}
                        uploadId={
                          item.individualPublication ? item.id : undefined
                        }
                      />
                      <PublicationSkipButton uploadId={item.id} />
                    </>
                  ) : null}
                  {item.youtubeVideoId ? (
                    <a
                      className="text-xs font-bold text-[#5f82ff]"
                      href={`https://www.youtube.com/watch?v=${item.youtubeVideoId}`}
                      rel="noreferrer"
                      target="_blank"
                    >
                      OPEN ↗
                    </a>
                  ) : item.reviewAvailable ? (
                    <Link
                      className="text-xs font-bold text-[#5f82ff]"
                      href={`/reviews/${item.runId}`}
                    >
                      DETAILS →
                    </Link>
                  ) : (
                    <span className="text-xs text-[#777f8d]">
                      Local clips deleted
                    </span>
                  )}
                </div>
              </article>
            ))}
            {publications.length === 0 && !error ? (
              <p className="px-6 py-20 text-center text-sm text-[#777f8d]">
                Approved clips will appear here when final rendering begins.
              </p>
            ) : null}
          </div>
        </div>
        <aside className="grid w-full shrink-0 gap-[18px] sm:grid-cols-3 lg:w-[360px] lg:grid-cols-1">
          <div className="rounded-lg border border-[#2b303b] p-6 sm:col-span-3 lg:col-span-1">
            <div className="flex items-center gap-3">
              <span className="flex size-9 items-center justify-center rounded bg-[#ff0033]/10 text-[#ff4d6f]">
                <Youtube size={18} />
              </span>
              <div>
                <SectionLabel>YouTube</SectionLabel>
                <p className="mt-1 text-sm font-bold text-white">
                  {!youtubeConnection
                    ? "Status unavailable"
                    : youtubeConnection.connected
                      ? youtubeConnection.channelTitle
                      : youtubeConnection.configured
                        ? "Not connected"
                        : "Configuration required"}
                </p>
              </div>
            </div>
            {!youtubeConnection ? (
              <p className="mt-5 text-xs leading-5 text-[#f05b70]">
                The workflow service is unavailable.
              </p>
            ) : youtubeConnection.configured ? (
              <a
                className={cn(
                  buttonVariants({ variant: "outline" }),
                  "mt-5 w-full",
                )}
                href="/api/youtube/oauth/start"
              >
                {youtubeConnection.connected
                  ? "Reconnect channel"
                  : "Connect channel"}
              </a>
            ) : (
              <p className="mt-5 text-xs leading-5 text-[#777f8d]">
                Add the YouTube OAuth client and encryption key to the workflow
                environment.
              </p>
            )}
          </div>
          <Receipt
            label="Set public"
            value={published.length}
            tone="text-[#2bb489]"
          />
          <Receipt
            label="In progress"
            value={inFlight.length}
            tone="text-[#5f82ff]"
          />
          <Receipt
            label="Viewing restricted / unavailable"
            value={restricted.length}
            tone="text-[#f05b70]"
          />
          <Receipt
            label="Needs attention"
            value={needsAttention.length}
            tone="text-[#f05b70]"
          />
          {published[0] ? (
            <div className="rounded-lg bg-[#141720] p-6 sm:col-span-3 lg:col-span-1">
              <SectionLabel>Latest receipt</SectionLabel>
              <p className="mt-5 text-lg font-bold text-white">
                {published[0].title}
              </p>
              <p className="mt-2 font-mono text-xs text-[#777f8d]">
                {published[0].youtubeVideoId}
              </p>
              <p className="mt-5 text-xs text-[#9aa1ae]">
                Published {formatDate(published[0].publishedAt)}
              </p>
            </div>
          ) : null}
        </aside>
      </section>
    </main>
  );
}

function Receipt({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone: string;
}) {
  return (
    <div className="rounded-lg border border-[#2b303b] p-6">
      <SectionLabel>{label}</SectionLabel>
      <p className={`mt-4 text-5xl font-black tracking-[-0.06em] ${tone}`}>
        {String(value).padStart(2, "0")}
      </p>
    </div>
  );
}
