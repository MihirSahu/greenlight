"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";

export function PublicationSkipButton({ uploadId }: { uploadId: string }) {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch(`/api/publications/${uploadId}/actions`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ action: "skip" }),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(
          body?.detail ?? "The publication could not be skipped.",
        );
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
        variant="outline"
      >
        {mutation.isPending ? "Skipping…" : "Skip clip"}
      </Button>
      {mutation.isSuccess ? (
        <span
          role="status"
          className="max-w-56 text-right text-xs text-[#9aa1ae]"
        >
          Clip skipped. The publisher will continue with the next clip.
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
