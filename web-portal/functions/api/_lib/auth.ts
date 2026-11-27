export interface Env {
  GOOGLE_SERVICE_ACCOUNT_EMAIL?: string;
  GOOGLE_PRIVATE_KEY?: string;
  GOOGLE_SHARED_DRIVE_ID?: string;
  GOOGLE_ROOT_FOLDER_NAME?: string;
  PORTAL_ACCESS_CODE?: string;
  TEAM_NUMBER?: string;
}

export function withCorsHeaders(headers?: HeadersInit): Headers {
  const out = new Headers(headers);
  out.set("Access-Control-Allow-Origin", "*");
  out.set("Access-Control-Allow-Methods", "GET, POST, OPTIONS");
  out.set("Access-Control-Allow-Headers", "Content-Type, Range, X-Portal-Code");
  out.set(
    "Access-Control-Expose-Headers",
    "Content-Range, Accept-Ranges, Content-Length, Content-Type"
  );
  return out;
}

export function jsonResponse(data: unknown, status = 200): Response {
  const headers = withCorsHeaders({ "Content-Type": "application/json; charset=utf-8" });
  return new Response(JSON.stringify(data), { status, headers });
}

function parseCookie(cookieHeader: string | null, name: string): string | null {
  if (!cookieHeader) return null;
  for (const part of cookieHeader.split(";")) {
    const [k, ...rest] = part.trim().split("=");
    if (k === name) return decodeURIComponent(rest.join("="));
  }
  return null;
}

export function isAuthorized(request: Request, env: Env): boolean {
  const expected = (env.PORTAL_ACCESS_CODE ?? "").trim();
  if (!expected) return true;

  const headerCode = request.headers.get("x-portal-code")?.trim();
  const cookieCode = parseCookie(request.headers.get("cookie"), "portal_auth")?.trim();
  const urlCode = new URL(request.url).searchParams.get("code")?.trim();

  return headerCode === expected || cookieCode === expected || urlCode === expected;
}

export function unauthorizedResponse(): Response {
  return jsonResponse({ error: "Access code required", authRequired: true }, 401);
}
