export interface Env {
  GOOGLE_SERVICE_ACCOUNT_EMAIL?: string;
  GOOGLE_PRIVATE_KEY?: string;
  GOOGLE_SHARED_DRIVE_ID?: string;
  GOOGLE_ROOT_FOLDER_NAME?: string;
  PORTAL_ACCESS_CODE?: string;
  /** Set to "true" to deliberately publish match data without an access code. */
  PORTAL_PUBLIC?: string;
  TEAM_NUMBER?: string;
}

const SESSION_COOKIE = "portal_session";
const SESSION_CONTEXT = "team118-portal-session-v1";
export const SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60;

/**
 * Baseline headers for every API response. The portal UI is same-origin, so there is no CORS;
 * `nosniff` stops browsers from rendering uploaded files as HTML.
 */
export function withCorsHeaders(headers?: HeadersInit): Headers {
  const out = new Headers(headers);
  out.set("X-Content-Type-Options", "nosniff");
  out.set("Referrer-Policy", "no-referrer");
  if (!out.has("Cache-Control")) out.set("Cache-Control", "private, no-store");
  return out;
}

export function jsonResponse(data: unknown, status = 200, headers?: HeadersInit): Response {
  const out = withCorsHeaders(headers);
  out.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(data), { status, headers: out });
}

function parseCookie(cookieHeader: string | null, name: string): string | null {
  if (!cookieHeader) return null;
  for (const part of cookieHeader.split(";")) {
    const [k, ...rest] = part.trim().split("=");
    if (k === name) {
      try {
        return decodeURIComponent(rest.join("="));
      } catch {
        return null;
      }
    }
  }
  return null;
}

/** Constant-time string comparison (avoids leaking the access code through response timing). */
export function timingSafeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const ab = enc.encode(a);
  const bb = enc.encode(b);
  let diff = ab.length ^ bb.length;
  const len = Math.max(ab.length, bb.length);
  for (let i = 0; i < len; i++) {
    diff |= (ab[i] ?? 0) ^ (bb[i] ?? 0);
  }
  return diff === 0;
}

export function expectedAccessCode(env: Env): string {
  return (env.PORTAL_ACCESS_CODE ?? "").trim();
}

/** Public access must be opted into explicitly; a missing access code fails closed. */
export function isPublicPortal(env: Env): boolean {
  return (env.PORTAL_PUBLIC ?? "").trim().toLowerCase() === "true" && !expectedAccessCode(env);
}

/**
 * Session token = HMAC-SHA256(access code, context). The raw code never sits in the cookie, and
 * changing PORTAL_ACCESS_CODE invalidates every existing session.
 */
export async function sessionToken(code: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(code),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(SESSION_CONTEXT));
  return Array.from(new Uint8Array(sig), (b) => b.toString(16).padStart(2, "0")).join("");
}

export function sessionCookie(token: string): string {
  return `${SESSION_COOKIE}=${token}; Path=/; Max-Age=${SESSION_MAX_AGE_SECONDS}; HttpOnly; Secure; SameSite=Lax`;
}

export async function isAuthorized(request: Request, env: Env): Promise<boolean> {
  const expected = expectedAccessCode(env);
  if (!expected) return isPublicPortal(env);

  // Only the session cookie issued by POST /api/auth grants access, so every guess of the raw
  // code goes through that one (delayed, rate-limited) endpoint.
  const cookieToken = parseCookie(request.headers.get("cookie"), SESSION_COOKIE);
  return Boolean(cookieToken) && timingSafeEqual(cookieToken!, await sessionToken(expected));
}

export function unauthorizedResponse(): Response {
  return jsonResponse({ error: "Access code required", authRequired: true }, 401);
}

/** Log details server-side; never echo upstream (Google API) errors to the browser. */
export function serverErrorResponse(err: unknown, publicMessage: string): Response {
  console.error(publicMessage, err);
  return jsonResponse({ error: publicMessage }, 500);
}
