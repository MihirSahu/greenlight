"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { cn } from "@/lib/utils";

const links = [
  { href: "/", label: "Operations" },
  { href: "/reviews", label: "Review" },
  { href: "/sources", label: "Sources" },
  { href: "/samples", label: "Samples" },
  { href: "/publications", label: "Publications" },
  { href: "/analytics", label: "Analytics" },
  { href: "/settings", label: "Settings" },
];

export function AppNavigation() {
  const pathname = usePathname();

  return (
    <nav className="sticky top-0 z-50 h-[72px] border-b border-[#2b303b] bg-[#090a0e]/95 backdrop-blur md:h-[88px]">
      <div className="flex h-full items-center justify-between gap-5 px-5 md:px-12">
        <Link className="flex shrink-0 items-center gap-3.5" href="/">
          <span className="size-[22px] rotate-[-8deg] rounded-[3px] bg-[#5f82ff]" />
          <span className="hidden text-xl font-black tracking-[-0.04em] text-[#f5f7fb] sm:block">
            GREENLIGHT
          </span>
        </Link>
        <div className="flex min-w-0 items-center gap-5 overflow-x-auto md:gap-8">
          {links.map(({ href, label }) => {
            const active =
              href === "/" ? pathname === "/" : pathname.startsWith(href);
            return (
              <Link
                key={href}
                className={cn(
                  "shrink-0 text-[12px] font-bold tracking-[0.08em] text-[#9aa1ae] uppercase transition hover:text-white md:text-[13px]",
                  active && "text-[#5f82ff]",
                )}
                href={href}
              >
                {label}
              </Link>
            );
          })}
        </div>
        <div aria-hidden className="hidden w-[120px] shrink-0 lg:block" />
      </div>
    </nav>
  );
}
