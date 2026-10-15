"use client";

import React, { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import type { ViewingAvailability } from "@greenlight/contracts";
import { Button } from "@/components/ui/button";

const labels: Record<ViewingAvailability["status"], string> = {
  checking: "Checking viewing availability",
  no_restriction_reported: "No restriction reported",
  restricted: "Restricted by country",
  blocked_worldwide: "Blocked worldwide",
  unavailable: "Unavailable — check Studio",
  private: "Private",
  processing: "YouTube processing",
  unknown: "Viewing availability unknown",
};

export function PublicationAvailability({
  uploadId,
  videoId,
  availability,
}: {
  uploadId: string;
  videoId: string;
  availability: ViewingAvailability | null;
}) {
  const router = useRouter();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch(
        `/api/publications/${uploadId}/availability/refresh`,
        { method: "POST" },
      );
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(body?.detail ?? "Availability check failed");
      }
    },
    onSuccess: () => router.refresh(),
  });
  const status = availability?.status ?? "checking";
  const blocked = ["blocked_worldwide", "unavailable", "restricted"].includes(
    status,
  );
  return (
    <div className="mt-3 space-y-2 text-xs">
      <p
        className={
          blocked ? "font-bold text-[#f05b70]" : "font-bold text-[#c4cad5]"
        }
      >
        Viewing: {labels[status]}
      </p>
      {availability ? (
        <>
          <p className="text-[#9aa1ae]">{availability.reason}</p>
          {status === "restricted" ? (
            <details className="text-[#9aa1ae]">
              <summary className="cursor-pointer">Country restrictions</summary>
              <p className="mt-2 break-words">
                {availability.allowedCountries !== null
                  ? `Allowed only in: ${availability.allowedCountries.join(", ")}`
                  : `Blocked in: ${availability.blockedCountries?.join(", ")}`}
              </p>
            </details>
          ) : null}
          <p className="text-[#777f8d]">
            Last checked:{" "}
            {new Date(availability.checkedAt)
              .toISOString()
              .slice(0, 19)
              .replace("T", " ") + " UTC"}
          </p>
          {availability.lastSuccessfulCheckAt && availability.error ? (
            <p className="text-[#777f8d]">
              Last successful check: {availability.lastSuccessfulCheckAt}
            </p>
          ) : null}
          {availability.error ? (
            <p className="text-[#f05b70]">{availability.error}</p>
          ) : null}
        </>
      ) : (
        <p className="text-[#777f8d]">Awaiting the first availability check.</p>
      )}
      <div className="flex flex-wrap items-center gap-3">
        <Button
          size="sm"
          variant="outline"
          disabled={mutation.isPending}
          onClick={() => mutation.mutate()}
        >
          {mutation.isPending ? "Checking…" : "Refresh status"}
        </Button>
        <a
          className="font-bold text-[#5f82ff]"
          target="_blank"
          rel="noreferrer"
          href={`https://studio.youtube.com/video/${encodeURIComponent(videoId)}/edit`}
        >
          View in YouTube Studio ↗
        </a>
      </div>
      {mutation.error ? (
        <p role="alert" className="text-[#f05b70]">
          {mutation.error.message}
        </p>
      ) : null}
    </div>
  );
}

// Refresh the displayed receipts, independently of the API observation schedule.
export function PublicationAutoRefresh({
  active = false,
}: {
  active?: boolean;
}) {
  const router = useRouter();
  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") router.refresh();
    };
    const timer = setInterval(refresh, active ? 3_000 : 30_000);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [router, active]);
  return null;
}
