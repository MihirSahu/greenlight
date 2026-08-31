import { type NextRequest, NextResponse } from "next/server";

import { isAllowedLoopbackHost } from "@/lib/request-validation";

export function proxy(request: NextRequest) {
  if (!isAllowedLoopbackHost(request.headers.get("host"))) {
    return NextResponse.json(
      { detail: "This local control surface accepts loopback hosts only" },
      { status: 421 },
    );
  }
  return NextResponse.next();
}

export const config = {
  matcher: "/:path*",
};
