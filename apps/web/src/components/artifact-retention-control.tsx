"use client";

import { useMutation } from "@tanstack/react-query";
import { HardDrive, Trash2 } from "lucide-react";
import { useState } from "react";

import {
  artifactCleanupResponseSchema,
  type ArtifactCleanupResponse,
} from "@greenlight/contracts";

import { Button } from "@/components/ui/button";

async function requestCleanup({
  confirmDeletion,
  previewToken,
}: {
  confirmDeletion: boolean;
  previewToken: string | null;
}) {
  const response = await fetch("/api/maintenance/artifacts/cleanup", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ confirmDeletion, previewToken }),
  });
  const body = (await response.json().catch(() => null)) as {
    detail?: string;
  } | null;
  if (!response.ok) {
    throw new Error(body?.detail ?? "Artifact cleanup failed.");
  }
  return artifactCleanupResponseSchema.parse(body);
}

export function ArtifactRetentionControl() {
  const [summary, setSummary] = useState<ArtifactCleanupResponse | null>(null);
  const mutation = useMutation({
    mutationFn: requestCleanup,
    onSuccess: setSummary,
  });

  return (
    <section className="mx-5 mt-8 overflow-hidden rounded-[7px] border border-[#2b303b] bg-[#141720] md:mx-12">
      <header className="flex flex-col gap-4 border-b border-[#2b303b] px-[22px] py-5 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="flex items-center gap-2 text-lg font-black">
            <HardDrive className="size-4 text-[#aab1bf]" /> Artifact retention
          </h2>
          <p className="mt-1 text-[13px] text-[#aab1bf]">
            Inspect expired, unreferenced workflow artifacts before deleting
            them.
          </p>
        </div>
        <Button
          disabled={mutation.isPending}
          onClick={() =>
            mutation.mutate({ confirmDeletion: false, previewToken: null })
          }
          type="button"
          variant="outline"
        >
          {mutation.isPending ? "Inspecting…" : "Preview cleanup"}
        </Button>
      </header>

      <div className="px-[22px] py-5 text-sm">
        {mutation.error ? (
          <p className="text-[#f05b70]">{mutation.error.message}</p>
        ) : summary ? (
          <div className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-4">
              <Metric
                label="Retention"
                value={`${summary.retentionDays} days`}
              />
              <Metric label="Files" value={String(summary.candidateFiles)} />
              <Metric
                label="Bytes"
                value={formatBytes(summary.candidateBytes)}
              />
              <Metric
                label={summary.dryRun ? "Mode" : "Deleted"}
                value={
                  summary.dryRun ? "Preview" : String(summary.deletedFiles)
                }
              />
            </div>
            {summary.errors.length > 0 ? (
              <ul className="space-y-1 text-xs text-[#f05b70]">
                {summary.errors.map((error) => (
                  <li key={error}>{error}</li>
                ))}
              </ul>
            ) : null}
            {summary.dryRun && summary.candidateFiles > 0 ? (
              summary.deletionEnabled ? (
                <div className="flex flex-col gap-3 border-t border-[#2b303b] pt-4 sm:flex-row sm:items-center sm:justify-between">
                  <p className="text-xs text-[#aab1bf]">
                    This deletes only the files in this preview after rechecking
                    eligibility and checksums.
                  </p>
                  <Button
                    className="bg-[#f05b70] text-white hover:bg-[#d84c61]"
                    disabled={mutation.isPending}
                    onClick={() =>
                      mutation.mutate({
                        confirmDeletion: true,
                        previewToken: summary.previewToken,
                      })
                    }
                    type="button"
                  >
                    <Trash2 className="size-4" /> Delete expired artifacts
                  </Button>
                </div>
              ) : (
                <p className="text-xs text-[#aab1bf]">
                  Deletion is disabled by the deployment configuration.
                </p>
              )
            ) : null}
          </div>
        ) : (
          <p className="text-[#aab1bf]">
            Cleanup is dry-run only until an operator previews the eligible set.
          </p>
        )}
      </div>
    </section>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-md bg-[#090a0e] p-3">
      <span className="block text-[10px] text-[#8f96a4] uppercase">
        {label}
      </span>
      <strong className="mt-1 block text-base text-white">{value}</strong>
    </div>
  );
}

function formatBytes(value: number) {
  if (value < 1_024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let amount = value / 1_024;
  let index = 0;
  while (amount >= 1_024 && index < units.length - 1) {
    amount /= 1_024;
    index += 1;
  }
  return `${amount.toFixed(amount >= 10 ? 1 : 2)} ${units[index]}`;
}
