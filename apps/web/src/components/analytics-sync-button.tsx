"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";

import { analyticsSyncResponseSchema } from "@greenlight/contracts";

import { Button, buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export function AnalyticsSyncButton({
  analyticsReady,
  configured,
  connected,
  connectionAvailable,
  publishedClips,
}: {
  analyticsReady: boolean;
  configured: boolean;
  connected: boolean;
  connectionAvailable: boolean;
  publishedClips: number;
}) {
  const client = useQueryClient();
  const router = useRouter();
  const mutation = useMutation({
    mutationFn: async () => {
      const response = await fetch("/api/analytics/sync", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({}),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(
          typeof body?.detail === "string"
            ? body.detail
            : "Analytics synchronization failed.",
        );
      }
      return analyticsSyncResponseSchema.parse(body);
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["analytics"] });
      router.refresh();
    },
  });

  if (!connectionAvailable) {
    return (
      <Button disabled variant="outline">
        YouTube unavailable
      </Button>
    );
  }

  if (!configured) {
    return (
      <a
        className={cn(buttonVariants({ variant: "outline" }))}
        href="/settings"
      >
        Configure YouTube
      </a>
    );
  }

  if (!connected || !analyticsReady) {
    return (
      <a
        className={cn(buttonVariants({ variant: "outline" }))}
        href="/api/youtube/oauth/start"
      >
        {connected ? "Grant analytics access" : "Connect YouTube"}
      </a>
    );
  }

  return (
    <div className="flex flex-col items-end gap-1.5">
      <Button
        disabled={mutation.isPending || publishedClips === 0}
        onClick={() => mutation.mutate()}
      >
        <RefreshCw
          className={cn("size-4", mutation.isPending && "animate-spin")}
        />
        {mutation.isPending ? "Synchronizing…" : "Sync analytics"}
      </Button>
      {mutation.error ? (
        <span className="max-w-72 text-right text-xs text-[#f05b70]">
          {mutation.error.message}
        </span>
      ) : null}
    </div>
  );
}
