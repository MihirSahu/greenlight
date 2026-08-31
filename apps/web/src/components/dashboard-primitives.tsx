import type { HTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export function PageHeader({
  title,
  eyebrow,
  actions,
  className,
}: {
  title: string;
  eyebrow?: string;
  actions?: React.ReactNode;
  className?: string;
}) {
  return (
    <header
      className={cn(
        "flex flex-col gap-5 border-b border-[#2b303b] px-5 py-8 md:flex-row md:items-center md:justify-between md:px-12 md:py-[38px]",
        className,
      )}
    >
      <div className="min-w-0">
        {eyebrow ? (
          <p className="mb-2 text-xs font-bold tracking-[0.12em] text-[#9aa1ae] uppercase">
            {eyebrow}
          </p>
        ) : null}
        <h1 className="text-[38px] leading-[42px] font-black tracking-[-0.05em] text-[#f5f7fb] md:text-[44px] md:leading-[48px]">
          {title}
        </h1>
      </div>
      {actions ? (
        <div className="flex shrink-0 items-center gap-2.5">{actions}</div>
      ) : null}
    </header>
  );
}

export function SectionLabel({
  className,
  ...props
}: HTMLAttributes<HTMLParagraphElement>) {
  return (
    <p
      className={cn(
        "text-xs font-bold tracking-[0.11em] text-[#9aa1ae] uppercase",
        className,
      )}
      {...props}
    />
  );
}

export function StatusPill({
  status,
  className,
}: {
  status: string;
  className?: string;
}) {
  const tone =
    status === "completed" ||
    status === "published" ||
    status === "approved" ||
    status === "ok"
      ? "border-[#2bb489]/35 text-[#2bb489]"
      : status === "failed" || status === "rejected" || status === "retryable"
        ? "border-[#f05b70]/35 text-[#f05b70]"
        : status === "running" ||
            status === "processing" ||
            status === "uploading"
          ? "border-[#5f82ff]/50 text-white"
          : "border-[#3a414e] text-[#c4cad5]";
  return (
    <span
      className={cn(
        "inline-flex items-center gap-2 rounded-full border px-3 py-2 text-[11px] font-bold tracking-[0.06em] uppercase",
        tone,
        className,
      )}
    >
      <span className="size-2 rounded-full bg-current" />
      {status.replaceAll("_", " ")}
    </span>
  );
}

export function EmptyState({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-44 items-center justify-center rounded-lg border border-dashed border-[#2b303b] px-6 text-center text-sm text-[#777f8d]">
      {children}
    </div>
  );
}

export function formatDate(value: string | Date | null | undefined) {
  if (!value) return "—";
  return new Intl.DateTimeFormat("en", {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

export function formatBytes(value: string | bigint | number) {
  const bytes = Number(value);
  if (!Number.isFinite(bytes)) return "—";
  if (bytes >= 1_073_741_824) return `${(bytes / 1_073_741_824).toFixed(1)} GB`;
  return `${(bytes / 1_048_576).toFixed(1)} MB`;
}

export function fileName(path: string) {
  return path.split(/[\\/]/).at(-1) ?? path;
}
