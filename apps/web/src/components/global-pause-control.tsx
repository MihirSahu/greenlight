"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CirclePause, CirclePlay } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";

export function GlobalPauseControl({
  initialPaused,
}: {
  initialPaused: boolean;
}) {
  const [paused, setPaused] = useState(initialPaused);
  const client = useQueryClient();
  const router = useRouter();
  useEffect(() => setPaused(initialPaused), [initialPaused]);
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch("/api/control", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ processingPaused: !paused }),
      });
      const body = (await response.json().catch(() => null)) as {
        processingPaused?: boolean;
        detail?: string;
      } | null;
      if (!response.ok || typeof body?.processingPaused !== "boolean") {
        throw new Error(body?.detail ?? "The global pause update failed.");
      }
      return body.processingPaused;
    },
    onSuccess: async (processingPaused) => {
      setPaused(processingPaused);
      await Promise.all([
        client.invalidateQueries({ queryKey: ["health"] }),
        client.invalidateQueries({ queryKey: ["workflows"] }),
      ]);
      router.refresh();
    },
  });

  return (
    <div className="flex flex-col items-end gap-1.5">
      <Button
        disabled={mutation.isPending}
        onClick={() => mutation.mutate()}
        variant={paused ? "default" : "outline"}
      >
        {paused ? (
          <CirclePlay className="size-4" />
        ) : (
          <CirclePause className="size-4" />
        )}
        {mutation.isPending ? "Updating…" : paused ? "Resume all" : "Pause all"}
      </Button>
      {mutation.error ? (
        <span className="max-w-64 text-right text-xs text-[#f05b70]">
          {mutation.error.message}
        </span>
      ) : null}
    </div>
  );
}
