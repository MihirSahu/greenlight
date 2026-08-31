import type { HTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export function Badge({
  className,
  ...props
}: HTMLAttributes<HTMLSpanElement>) {
  return (
    <span
      className={cn(
        "inline-flex items-center rounded-full border border-[#3a414e] bg-transparent px-2.5 py-1 text-[11px] font-bold tracking-[0.06em] text-[#c4cad5] uppercase",
        className,
      )}
      {...props}
    />
  );
}
