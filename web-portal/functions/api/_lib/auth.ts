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
export function withSecurityHeaders(headers?: HeadersInit): Headers {
  const out = new Headers(headers);
  out.set("X-Content-Type-Options", "nosniff");
  out.set("Referrer-Policy", "no-referrer");
  if (!out.has("Cache-Control")) out.set("Cache-Control", "private, no-store");
  return out;
}

export function jsonResponse(data: unknown, status = 200, headers?: HeadersInit): Response {
  const out = withSecurityHeaders(headers);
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

/** Constant-time byte comparison for fixed-length digests. */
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

async function hmacHex(secret: string, message: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message));
  return Array.from(new Uint8Array(sig), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Constant-time access code check comparing fixed-length SHA-256 digests (never leaks length). */
export async function verifyAccessCode(provided: string, expected: string): Promise<boolean> {
  if (!provided || !expected) return false;
  const [da, db] = await Promise.all([
    hmacHex(SESSION_CONTEXT, provided),
    hmacHex(SESSION_CONTEXT, expected),
  ]);
  return timingSafeEqual(da, db);
}

export function expectedAccessCode(env: Env): string {
  return (env.PORTAL_ACCESS_CODE ?? "").trim();
}

/** Public access must be opted into explicitly; a missing access code fails closed. */
export function isPublicPortal(env: Env): boolean {
  return (env.PORTAL_PUBLIC ?? "").trim().toLowerCase() === "true" && !expectedAccessCode(env);
}

/**
 * Signed session token = `<expEpochSec>.<HMAC-SHA256(access code, context + ":" + expEpochSec)>`.
 * The raw code never sits in the cookie, expiry is enforced server-side, and rotating
 * PORTAL_ACCESS_CODE invalidates every existing session immediately.
 */
export async function sessionToken(code: string, nowSec = Math.floor(Date.now() / 1000)): Promise<string> {
  const exp = nowSec + SESSION_MAX_AGE_SECONDS;
  const mac = await hmacHex(code, `${SESSION_CONTEXT}:${exp}`);
  return `${exp}.${mac}`;
}

export async function verifySessionToken(
  token: string,
  expectedCode: string,
  nowSec = Math.floor(Date.now() / 1000)
): Promise<boolean> {
  const dot = token.indexOf(".");
  if (dot <= 0) return false;
  const expRaw = token.slice(0, dot);
  const mac = token.slice(dot + 1);
  if (!/^\d{1,12}$/.test(expRaw) || !/^[0-9a-f]{64}$/.test(mac)) return false;
  const exp = Number(expRaw);
  if (!Number.isFinite(exp) || exp <= nowSec) return false;
  const expectedMac = await hmacHex(expectedCode, `${SESSION_CONTEXT}:${exp}`);
  return timingSafeEqual(mac, expectedMac);
}

function isHttpsRequest(request?: Request): boolean {
  if (!request) return true;
  try {
    const url = new URL(request.url);
    if (url.protocol === "https:") return true;
    const forwardedProto = request.headers.get("x-forwarded-proto");
    if (forwardedProto && forwardedProto.split(",")[0].trim().toLowerCase() === "https") {
      return true;
    }
    return false;
  } catch {
    return true;
  }
}

export function sessionCookie(token: string, request?: Request): string {
  const secure = isHttpsRequest(request) ? "; Secure" : "";
  return `${SESSION_COOKIE}=${token}; Path=/; Max-Age=${SESSION_MAX_AGE_SECONDS}; HttpOnly${secure}; SameSite=Lax`;
}

export function clearSessionCookie(request?: Request): string {
  const secure = isHttpsRequest(request) ? "; Secure" : "";
  return `${SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly${secure}; SameSite=Lax`;
}

export async function isAuthorized(request: Request, env: Env): Promise<boolean> {
  const expected = expectedAccessCode(env);
  if (!expected) return isPublicPortal(env);

  // Only the session cookie issued by POST /api/auth grants access, so every guess of the raw
  // code goes through that one (delayed, rate-limited) endpoint.
  const cookieToken = parseCookie(request.headers.get("cookie"), SESSION_COOKIE);
  return Boolean(cookieToken) && (await verifySessionToken(cookieToken!, expected));
}

export function unauthorizedResponse(): Response {
  return jsonResponse({ error: "Access code required", authRequired: true }, 401);
}

/** Log details server-side; never echo upstream (Google API) errors to the browser. */
export function serverErrorResponse(err: unknown, publicMessage: string): Response {
  console.error(publicMessage, err);
  return jsonResponse({ error: publicMessage }, 500);
}
