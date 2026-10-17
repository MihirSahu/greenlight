"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";

export function PublicationRetryButton({
  runId,
  uploadId,
}: {
  runId: string;
  uploadId?: string;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch(
        uploadId
          ? `/api/publications/${uploadId}/actions`
          : `/api/workflows/${runId}/actions`,
        {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ action: "retry" }),
        },
      );
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(body?.detail ?? "The publication retry failed.");
      }
    },
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: ["workflows"] }),
        client.invalidateQueries({ queryKey: ["publications"] }),
      ]);
      router.refresh();
    },
  });
  return (
    <div className="flex flex-col items-end gap-1">
      <Button
        disabled={mutation.isPending}
        onClick={() => mutation.mutate()}
        size="sm"
      >
        {mutation.isPending ? "Retrying…" : "Retry"}
      </Button>
      {mutation.isSuccess ? (
        <span
          role="status"
          className="max-w-56 text-right text-xs text-[#9aa1ae]"
        >
          Retry requested. Waiting for the publisher.
        </span>
      ) : null}
      {mutation.error ? (
        <span className="max-w-56 text-right text-xs text-[#f05b70]">
          {mutation.error.message}
        </span>
      ) : null}
    </div>
  );
}
