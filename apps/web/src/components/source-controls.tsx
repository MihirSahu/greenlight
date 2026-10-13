"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Play, ScanSearch, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";

import type {
  SourceScanResponse,
  SourceResetResponse,
} from "@greenlight/contracts";

import { Button } from "@/components/ui/button";

export function DeleteSourceClipsButton({
  sourceId,
  sourceName,
}: {
  sourceId: string;
  sourceName: string;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch(`/api/sources/${sourceId}/runs`, {
        method: "DELETE",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ confirmed: true }),
      });
      if (!response.ok)
        return readFailure(response, "Could not delete these clips.");
      return (await response.json()) as SourceResetResponse;
    },
    onSuccess: async () => {
      await client.invalidateQueries();
      router.refresh();
    },
  });
  return (
    <div className="flex flex-col items-end gap-2">
      <Button
        size="sm"
        variant="outline"
        className="text-[#f05b70]"
        disabled={mutation.isPending}
        aria-label={`Delete clips from ${sourceName}`}
        onClick={() => {
          if (
            window.confirm(
              `Delete all local clips from “${sourceName}” and clear its review queue?\n\nPublication records, YouTube links, and analytics are kept. The original video, saved Settings, and reusable processing caches are kept. Already uploaded YouTube videos are not deleted. Pending uploads will be stopped.\n\nAfterward, save your Settings and click Start to regenerate. Local file deletion cannot be undone.`,
            )
          ) {
            mutation.mutate();
          }
        }}
      >
        <Trash2 className="size-3.5" />
        {mutation.isPending ? "Deleting…" : "Delete clips"}
      </Button>
      {mutation.error || mutation.data?.warning ? (
        <p role="alert" className="max-w-64 text-right text-xs text-[#f05b70]">
          {mutation.error?.message ?? mutation.data?.warning}
        </p>
      ) : null}
      {mutation.isSuccess && !mutation.data.warning ? (
        <p role="status" className="max-w-64 text-right text-xs text-[#9aa1ae]">
          Local clips deleted. Publication and analytics history kept. Ready to
          start again.
        </p>
      ) : null}
    </div>
  );
}

async function readFailure(
  response: Response,
  fallback: string,
): Promise<never> {
  const body = (await response.json().catch(() => null)) as {
    detail?: string;
  } | null;
  throw new Error(body?.detail ?? fallback);
}

export function ScanSourcesButton({
  disabled = false,
}: {
  disabled?: boolean;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch("/api/sources/scan", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ ownershipAcknowledged: true }),
      });
      if (!response.ok) return readFailure(response, "Source scan failed.");
      return (await response.json()) as SourceScanResponse;
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["sources"] });
      router.refresh();
    },
  });

  return (
    <div className="flex flex-col items-end gap-2">
      <Button
        disabled={disabled || mutation.isPending}
        onClick={() => mutation.mutate()}
      >
        <ScanSearch className="size-4" />
        {mutation.isPending ? "Scanning…" : "Scan source folder"}
      </Button>
      {mutation.data ? (
        <p className="text-right text-xs text-[#9aa1ae]">
          {mutation.data.registered} new · {mutation.data.existing} existing ·{" "}
          {mutation.data.skipped} skipped · {mutation.data.removed} removed
        </p>
      ) : null}
      {mutation.error ? (
        <p className="max-w-72 text-right text-xs text-[#f05b70]">
          {mutation.error.message}
        </p>
      ) : null}
    </div>
  );
}

export function StartSourceButton({
  sourceId,
  label = "Start",
}: {
  sourceId: string;
  label?: string;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch(`/api/sources/${sourceId}/runs`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!response.ok)
        return readFailure(response, "Could not start this source.");
      return response.json();
    },
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: ["sources"] }),
        client.invalidateQueries({ queryKey: ["workflows"] }),
      ]);
      router.refresh();
    },
  });

  return (
    <div className="flex flex-col items-end gap-2">
      <Button
        disabled={mutation.isPending}
        onClick={() => mutation.mutate()}
        size="sm"
      >
        <Play className="size-3.5" />
        {mutation.isPending ? "Starting…" : label}
      </Button>
      {mutation.error ? (
        <p className="max-w-64 text-right text-xs text-[#f05b70]">
          {mutation.error.message}
        </p>
      ) : null}
    </div>
  );
}
