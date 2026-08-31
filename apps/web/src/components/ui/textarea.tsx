import type { TextareaHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export function Textarea({
  className,
  ...props
}: TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      className={cn(
        "min-h-24 w-full resize-y rounded-[4px] border border-[#3a414e] bg-[#0d0f14] px-3 py-3 text-sm leading-5 text-[#f5f7fb] outline-none transition placeholder:text-[#666d79] focus:border-[#5f82ff] disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      {...props}
    />
  );
}
