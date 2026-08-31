import { cva, type VariantProps } from "class-variance-authority";
import type { ButtonHTMLAttributes } from "react";

import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex h-10 shrink-0 items-center justify-center gap-2 rounded-[4px] px-4 text-[13px] font-bold tracking-[0.02em] transition-colors outline-none focus-visible:ring-2 focus-visible:ring-[#5f82ff]/60 disabled:pointer-events-none disabled:opacity-40",
  {
    variants: {
      variant: {
        default: "bg-[#5f82ff] text-white hover:bg-[#6d8cff]",
        secondary: "bg-[#141720] text-white hover:bg-[#1c2029]",
        outline:
          "border border-[#3a414e] bg-transparent text-[#f5f7fb] hover:bg-[#141720]",
        ghost:
          "bg-transparent text-[#9aa1ae] hover:bg-[#141720] hover:text-white",
        destructive: "bg-[#f05b70] text-white hover:bg-[#f16d7f]",
      },
      size: {
        default: "h-10 px-4",
        sm: "h-8 px-3 text-xs",
        lg: "h-[54px] px-6 text-sm",
        icon: "size-10 p-0",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> &
  VariantProps<typeof buttonVariants>;

export function Button({
  className,
  type = "button",
  variant,
  size,
  ...props
}: ButtonProps) {
  return (
    <button
      type={type}
      className={cn(buttonVariants({ variant, size }), className)}
      {...props}
    />
  );
}

export { buttonVariants };
