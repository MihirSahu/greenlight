import type { InputHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

export function Input({
  className,
  ...props
}: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={cn(
        "h-11 w-full rounded-[4px] border border-[#3a414e] bg-[#0d0f14] px-3 text-sm text-[#f5f7fb] outline-none transition placeholder:text-[#666d79] focus:border-[#5f82ff] disabled:cursor-not-allowed disabled:opacity-50",
        className,
      )}
      {...props}
    />
  );
}
