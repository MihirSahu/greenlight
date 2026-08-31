export function hasJsonContentType(request: Request): boolean {
  const contentType = request.headers.get("content-type");
  return (
    contentType?.split(";", 1)[0]?.trim().toLowerCase() === "application/json"
  );
}

export function isAllowedLoopbackHost(hostHeader: string | null): boolean {
  if (!hostHeader || /[\\/@\s]/.test(hostHeader)) {
    return false;
  }
  try {
    const hostname = new URL(`http://${hostHeader}`).hostname.toLowerCase();
    if (hostname === "localhost" || hostname === "localhost.") {
      return true;
    }
    if (hostname === "[::1]" || hostname === "::1") {
      return true;
    }
    const octets = hostname.split(".");
    return (
      octets.length === 4 &&
      octets[0] === "127" &&
      octets.every((octet) => /^\d{1,3}$/.test(octet) && Number(octet) <= 255)
    );
  } catch {
    return false;
  }
}
