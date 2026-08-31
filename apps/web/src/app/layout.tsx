import type { Metadata } from "next";

import { AppNavigation } from "@/components/app-navigation";
import { QueryProvider } from "@/components/providers/query-provider";

import "./globals.css";

export const metadata: Metadata = {
  title: "Greenlight",
  description: "Local-first long-form to Shorts workflow",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html className="dark" lang="en">
      <body>
        <QueryProvider>
          <AppNavigation />
          {children}
        </QueryProvider>
      </body>
    </html>
  );
}
