"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

import type { WorkflowAction, WorkflowRun } from "@greenlight/contracts";

import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

const allowedActions: Partial<Record<WorkflowRun["status"], WorkflowAction[]>> =
  {
    runnable: ["pause"],
    running: ["pause"],
    paused: ["resume"],
    retryable: ["retry"],
    failed: [],
    waiting_for_review: [],
  };

export function WorkflowActions({ run }: { run: WorkflowRun }) {
  const router = useRouter();
  const client = useQueryClient();
  const [candidateCeiling, setCandidateCeiling] = useState("");
  const actions =
    run.status === "user_action_required"
      ? run.requiredAction
        ? [run.requiredAction]
        : []
      : (allowedActions[run.status] ?? []);
  const mutation = useMutation({
    mutationFn: async (action: WorkflowAction) => {
      const response = await fetch(`/api/workflows/${run.id}/actions`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          action,
          ...(action === "confirm_candidate_volume" && candidateCeiling
            ? { candidateHardCeiling: Number(candidateCeiling) }
            : {}),
        }),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as {
          detail?: string;
        } | null;
        throw new Error(body?.detail ?? "The workflow action failed.");
      }
      return response.json();
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["workflows"] });
      router.refresh();
    },
  });

  if (run.status === "waiting_for_review")
    return (
      <Link
        className={cn(buttonVariants({ size: "sm" }), "whitespace-nowrap")}
        href={`/reviews/${run.id}`}
      >
        Review clips
      </Link>
    );
  if (actions.length === 0) return null;
  return (
    <div className="flex flex-col items-end gap-2">
      <div className="flex items-center gap-2">
        {run.requiredAction === "confirm_candidate_volume" ? (
          <Input
            aria-label="Candidate hard ceiling"
            className="w-36"
            disabled={mutation.isPending}
            min={1}
            onChange={(event) => setCandidateCeiling(event.target.value)}
            placeholder="New ceiling"
            type="number"
            value={candidateCeiling}
          />
        ) : null}
        {actions.map((action) => (
          <Button
            disabled={mutation.isPending}
            key={action}
            onClick={() => mutation.mutate(action)}
            size="sm"
            variant={action === "pause" ? "outline" : "default"}
          >
            {mutation.isPending
              ? "Working…"
              : action === "confirm_candidate_volume"
                ? "Preview all"
                : action}
          </Button>
        ))}
      </div>
      {mutation.error ? (
        <p className="max-w-64 text-right text-xs text-[#f05b70]">
          {mutation.error.message}
        </p>
      ) : null}
    </div>
  );
}
