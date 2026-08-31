"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCheck, ListX } from "lucide-react";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";

export function ReviewGateActions({
  runId,
  runStateRevision,
  pendingCount,
  waitingForReview,
  candidateActionPending,
  hasUnsavedChanges,
}: {
  runId: string;
  runStateRevision: number;
  pendingCount: number;
  waitingForReview: boolean;
  candidateActionPending: boolean;
  hasUnsavedChanges: boolean;
}) {
  const router = useRouter();
  const client = useQueryClient();
  const mutation = useMutation({
    mutationFn: async (kind: "reject" | "complete") => {
      const response =
        kind === "reject"
          ? await fetch(`/api/reviews/${runId}/reject-remaining`, {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({
                expectedRunStateRevision: runStateRevision,
              }),
            })
          : await fetch(`/api/workflows/${runId}/actions`, {
              method: "POST",
              headers: { "content-type": "application/json" },
              body: JSON.stringify({ action: "complete_review" }),
            });
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(body?.detail ?? "The review action failed.");
      }
      return response.json();
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["reviews", runId] });
      router.refresh();
    },
  });
  if (!waitingForReview) return null;
  return (
    <div className="grid gap-2">
      {pendingCount > 0 ? (
        <Button
          disabled={
            mutation.isPending || candidateActionPending || hasUnsavedChanges
          }
          onClick={() => mutation.mutate("reject")}
          size="sm"
          variant="ghost"
        >
          <ListX className="size-3.5" />
          Reject remaining {pendingCount}
        </Button>
      ) : (
        <Button
          disabled={
            mutation.isPending || candidateActionPending || hasUnsavedChanges
          }
          onClick={() => mutation.mutate("complete")}
          size="sm"
          variant="secondary"
        >
          <CheckCheck className="size-3.5" />
          Complete review
        </Button>
      )}
      {mutation.error ? (
        <p className="text-center text-xs text-[#f05b70]">
          {mutation.error.message}
        </p>
      ) : null}
      {hasUnsavedChanges ? (
        <p className="text-center text-xs text-[#f5b942]">
          Save or reject this clip before leaving the review gate.
        </p>
      ) : null}
    </div>
  );
}
